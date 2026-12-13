"""Joint and order-by-order blending with shared input limits."""
import argparse
import csv
import json
from math import fsum, isclose, isfinite
from pathlib import Path

from blend_io import read_input, validate


def _require_close(actual, expected, label):
    if not isfinite(actual) or not isclose(actual, expected, rel_tol=1e-9, abs_tol=1e-8):
        raise ArithmeticError(f'{label}: expected {expected}, got {actual}')


def _account(data, allocations, *, partial=False):
    """Rebuild delivered masses and endpoint fractions directly from input kg."""
    lots = {lot['id']: lot for lot in data['lots']}
    used = {key: [] for key in lots}
    orders = {}
    deficits = {}
    if allocations.keys() != {order['id'] for order in data['orders']}:
        raise ArithmeticError('order set differs from demand')
    for order in data['orders']:
        name = order['id']
        inputs = allocations[name]
        retained = {}
        for key, amount in inputs.items():
            if key not in lots or not isfinite(amount) or amount < 0:
                raise ArithmeticError(f'{name}: invalid input for {key}')
            used[key].append(amount)
            retained[key] = amount * lots[key]['yield']
        output = fsum(retained.values())
        demand = order['demand_kg']
        if not partial or output > demand:
            _require_close(output, demand, name)
            if not output:
                raise ArithmeticError(f'{name}: positive demand with no output')
        if partial:
            deficits[name] = max(0.0, demand - output)
        composition = {}
        if output:
            for component, (low, high) in order['spec'].items():
                bounds = [fsum(mass * lots[k]['assay'][component][end]
                               for k, mass in retained.items()) / output for end in (0, 1)]
                if bounds[0] < low - 1e-10 or bounds[1] > high + 1e-10:
                    raise ArithmeticError(f'{name}: {component} outside specification')
                composition[component] = bounds
        orders[name] = {'inputs_kg': inputs, 'output_kg': output, 'composition': composition}

    balances = {}
    for key, lot in lots.items():
        total = fsum(used[key])
        limit = lot['limit_kg']
        if total > limit:
            _require_close(total, limit, key)
        balances[key] = {'kind': lot['kind'], 'used_kg': total,
                         'remaining_kg': max(0.0, limit - total)}
    if partial:
        return {'status': 'infeasible', 'shortfall_kg': fsum(deficits.values()),
                'shortfall_by_order_kg': deficits}
    cost = fsum(row['used_kg'] * lots[key]['cost_per_kg'] for key, row in balances.items())
    bought = fsum(row['used_kg'] for row in balances.values() if row['kind'] == 'purchase')
    loss = fsum(row['used_kg'] * (1 - lots[key]['yield']) for key, row in balances.items())
    return {'status': 'optimal', 'cost': cost, 'purchase_kg': bought, 'loss_kg': loss,
            'orders': orders, 'lots': balances}


def verify(data, plan):
    """Check feasibility and reported totals without constructing or solving an LP."""
    validate(data)
    try:
        allocations = {key: order['inputs_kg'] for key, order in plan['orders'].items()}
        expected = _account(data, allocations)
        if plan['status'] != 'optimal' or plan['lots'] != expected['lots'] or plan['orders'] != expected['orders']:
            raise ArithmeticError('order or lot balances do not match inputs')
        for key in ('cost', 'purchase_kg', 'loss_kg'):
            _require_close(plan[key], expected[key], key)
    except (KeyError, TypeError, AttributeError, OverflowError) as exc:
        raise ArithmeticError('malformed plan') from exc


def _optimize(lots, orders, caps):
    """Variables are fractions of each order's retained mass from each lot."""
    if not orders:
        return {}, 0.0, False
    if not lots:
        return {o['id']: {} for o in orders}, 0.0, True
    import numpy as np
    from scipy.optimize import linprog
    from scipy.sparse import coo_matrix, eye, kron, vstack

    n = len(lots)
    m = len(orders)
    demand = np.array([o['demand_kg'] for o in orders], dtype=float)
    with np.errstate(over='raise', invalid='raise', divide='raise'):
        kg = demand[:, None] / np.array([lot['yield'] for lot in lots], dtype=float)
        costs = kg * [lot['cost_per_kg'] for lot in lots]
    # Sum of shares is one for full delivery. Inventory counts inputs before loss.
    fill = kron(eye(m), np.ones((1, n)), format='csr')
    values = list(kg.ravel())
    columns = list(range(m * n))
    rows = list(range(n)) * m
    limits = list(caps)
    for j, order in enumerate(orders):
        for component, spec in order['spec'].items():
            for end, sign in ((0, -1), (1, 1)):
                # Homogeneous bounds still apply when diagnosing partial delivery.
                delta = [sign * (lot['assay'][component][end] - spec[end]) for lot in lots]
                scale = max(delta)
                if scale <= 0:
                    continue
                for i, value in enumerate(delta):
                    if value:
                        rows.append(len(limits))
                        columns.append(j * n + i)
                        values.append(value / scale)
                limits.append(0.0)
    matrix = coo_matrix((values, (rows, columns)), shape=(len(limits), n * m)).tocsr()
    options = {'primal_feasibility_tolerance': 1e-9, 'dual_feasibility_tolerance': 1e-9}
    try:
        result = linprog(costs.ravel(), A_ub=matrix, b_ub=limits, A_eq=fill,
                         b_eq=np.ones(m), method='highs', options=options)
        partial = result.status == 2
        if partial:
            result = linprog(-demand.repeat(n), A_ub=vstack((matrix, fill)),
                             b_ub=limits + [1.0] * m, method='highs', options=options)
    except ValueError as exc:
        raise ArithmeticError(f'LP construction failed: {exc}') from exc
    if not result.success or not np.isfinite(result.x).all() or not isfinite(result.fun):
        raise ArithmeticError(f'LP status {result.status}: {result.message}')
    amounts = kg * result.x.reshape(m, n)
    allocations = {o['id']: {lot['id']: float(x) for lot, x in zip(lots, row) if x != 0}
                   for o, row in zip(orders, amounts)}
    return allocations, float(result.fun), partial


def _plan(data, sequential):
    lots, orders = data['lots'], data['orders']
    caps = [lot['limit_kg'] for lot in lots]
    allocations = {}
    costs = []
    groups = ([order] for order in orders) if sequential else (orders,)
    for group in groups:
        inputs, objective, partial = _optimize(lots, group, caps)
        if partial:
            remaining = [dict(lot, limit_kg=cap) for lot, cap in zip(lots, caps)]
            report = _account({'lots': remaining, 'orders': group}, inputs, partial=True)
            demand = fsum(o['demand_kg'] for o in group)
            _require_close(demand - report['shortfall_kg'], -objective, 'delivered mass')
            if report['shortfall_kg'] <= 0:
                raise ArithmeticError('solver reported infeasibility with zero shortfall')
            if sequential:
                report['failed_order'] = group[0]['id']
            return report
        allocations.update(inputs)
        costs.append(objective)
        if sequential:
            recipe = inputs[group[0]['id']]
            for i, lot in enumerate(lots):
                caps[i] = max(0.0, caps[i] - recipe.get(lot['id'], 0.0))
    plan = _account(data, allocations)
    _require_close(plan['cost'], fsum(costs), 'objective')
    return plan


def solve(data):
    validate(data)
    return _plan(data, sequential=False)


def compare(data):
    joint = solve(data)
    sequential = _plan(data, sequential=True)
    difference = None
    if joint['status'] == sequential['status'] == 'optimal':
        difference = sequential['cost'] - joint['cost']
    return {'joint': joint, 'sequential': sequential, 'cost_difference': difference}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', type=Path, help='JSON file or directory with lots.csv and orders.csv')
    parser.add_argument('--compare', action='store_true', help='also solve in input order')
    args = parser.parse_args()
    try:
        data = read_input(args.input)
        result = compare(data) if args.compare else solve(data)
        joint = result['joint'] if args.compare else result
        code = 0 if joint['status'] == 'optimal' else 3
    except (ValueError, OSError, csv.Error, RecursionError) as exc:
        result, code = {'status': 'invalid_input', 'error': str(exc)}, 2
    except ArithmeticError as exc:
        result, code = {'status': 'solver_error', 'error': str(exc)}, 4
    print(json.dumps(result, allow_nan=False, indent=2))
    return code


if __name__ == '__main__':
    raise SystemExit(main())
