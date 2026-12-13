"""Consumer checks using synthetic inventories. No network or source writes."""
from copy import deepcopy
from fractions import Fraction
from itertools import product
import json
from math import isclose
from pathlib import Path
import random
import subprocess
import sys
import tempfile

from project import compare, solve, verify


ROOT = Path(__file__).resolve().parent
DEMO = json.loads((ROOT / 'demo.json').read_text(encoding='utf-8'))
EXPECTED = json.loads((ROOT / 'contract.json').read_text(encoding='utf-8'))['demo']


def close(actual, expected):
    assert isclose(actual, float(expected), abs_tol=1e-7, rel_tol=1e-9), (actual, expected)


def check_plans():
    data = deepcopy(DEMO)
    result = compare(data)
    assert data == DEMO
    joint, sequential = result['joint'], result['sequential']
    for name, plan in [('joint', joint), ('sequential', sequential)]:
        assert plan['status'] == 'optimal'
        close(plan['cost'], EXPECTED[name + '_cost'])
        close(plan['purchase_kg'], EXPECTED[name + '_purchase_kg'])
    close(joint['loss_kg'], EXPECTED['joint_loss_kg'])
    close(joint['orders']['standard']['inputs_kg']['regular'], 125)
    close(joint['orders']['strict']['inputs_kg']['low'], 100)
    close(joint['lots']['regular']['remaining_kg'], 0)
    close(sequential['lots']['regular']['remaining_kg'], 125)
    close(result['cost_difference'], 350)
    for field, bad in [('cost', 0), ('loss_kg', 0), ('purchase_kg', 1)]:
        corrupted = deepcopy(joint)
        corrupted[field] = bad
        try:
            verify(data, corrupted)
        except ArithmeticError:
            continue
        raise AssertionError(f'incorrect {field} accepted')
    corrupted = deepcopy(joint)
    corrupted['orders']['strict']['inputs_kg'] = {'regular': 125}
    try:
        verify(data, corrupted)
    except ArithmeticError:
        pass
    else:
        raise AssertionError('duplicate use of regular lot accepted')
    data['orders'].reverse()
    result = compare(data)
    for name in ('joint', 'sequential'):
        close(result[name]['cost'], EXPECTED['reversed_' + name + '_cost'])
    print('PASS joint and sequential costs, reversed order, yield, purchase and independent recomputation')


def check_bounds():
    data = deepcopy(DEMO)
    data['lots'] = data['lots'][:1]
    data['orders'] = data['orders'][1:]
    lot = data['lots'][0]
    # A midpoint-only optimizer would accept this lot at 0.002.
    lot['assay']['A'] = [0.001, 0.003]
    assert solve(data)['status'] == 'infeasible'
    lot['assay']['A'] = [0.002, 0.002]
    lot['assay']['B'] = [0.02, 0.04]
    data['orders'][0]['spec']['B'] = [0.02, 0.04]
    assert solve(data)['status'] == 'optimal'
    lot['assay']['B'][0] = 0.019
    assert solve(data)['status'] == 'infeasible'
    data = deepcopy(DEMO)
    data['lots'] = data['lots'][:1]
    assert all(solve(dict(data, orders=[order]))['status'] == 'optimal' for order in data['orders'])
    shortage = solve(data)
    assert shortage['status'] == 'infeasible'
    close(shortage['shortfall_kg'], 100)
    data['lots'][0]['limit_kg'] = 0
    close(solve(data)['shortfall_kg'], 200)
    close(solve(dict(data, lots=[]))['shortfall_kg'], 200)
    empty = solve(dict(data, orders=[]))
    assert empty['status'] == 'optimal' and empty['cost'] == 0 and not empty['orders']
    scarce = deepcopy(DEMO)
    scarce['lots'].pop()
    comparison = compare(scarce)
    assert comparison['joint']['status'] == 'optimal'
    assert comparison['sequential']['status'] == 'infeasible'
    assert comparison['sequential']['failed_order'] == 'strict'
    assert comparison['cost_difference'] is None
    print('PASS interval endpoints, multi-component bounds, shortages, empty and priority failure')


def check_invalid():
    for key, value in [('assay', {}), ('assay', {'A': [0.05, 0.01]}),
                       ('assay', {'A': [0, 1.01]}), ('yield', 0), ('yield', True),
                       ('kind', 'unknown'), ('limit_kg', -1), ('cost_per_kg', float('nan')),
                       ('id', 'regular')]:
        data = deepcopy(DEMO)
        data['lots'][0][key] = value
        try:
            solve(data)
        except ValueError:
            continue
        raise AssertionError(f'invalid input accepted: {key}={value}')
    print('PASS missing, malformed and duplicate inputs')


def rational_optimum(data):
    """Two lots. Eliminate the second mass analytically, then intersect exact intervals."""
    a, b = data['lots']
    q = lambda x: Fraction(str(x))
    total = lower = upper = Fraction(0)
    for order in data['orders']:
        mass = q(order['demand_kg'])
        lo, hi = Fraction(0), mass
        for component, limits in order['spec'].items():
            for end, direction in [(0, -1), (1, 1)]:
                first = q(a['assay'][component][end])
                second = q(b['assay'][component][end])
                slope = direction * (first - second)
                bound = direction * (q(limits[end]) - second) * mass
                if slope > 0:
                    hi = min(hi, bound / slope)
                elif slope < 0:
                    lo = max(lo, bound / slope)
                elif bound < 0:
                    return None
        if lo > hi:
            return None
        total += mass
        lower += lo
        upper += hi
    lower = max(lower, total - q(b['limit_kg']) * q(b['yield']))
    upper = min(upper, q(a['limit_kg']) * q(a['yield']))
    if lower > upper:
        return None
    ca, cb = (q(lot['cost_per_kg']) / q(lot['yield']) for lot in (a, b))
    return min(x * ca + (total - x) * cb for x in (lower, upper))


def check_oracle():
    rng = random.Random(1714)
    reachable = 0
    for y, cost, first, second in product([0.5, 0.8, 1], [1, 7], range(4), range(4)):
        data = deepcopy(DEMO)
        data['lots'].pop()
        a, b = data['lots']
        a.update({'yield': y, 'cost_per_kg': cost, 'limit_kg': rng.randint(60, 270)})
        b['limit_kg'] = rng.randint(50, 220)
        for order, index in zip(data['orders'], (first, second)):
            order['demand_kg'] = rng.randint(30, 100)
            order['spec']['A'] = [[0, 0.002], [0.003, 0.008], [0, 0.01], [0.004, 0.007]][index]
        expected = rational_optimum(data)
        plan = solve(data)
        if expected is None:
            assert plan['status'] == 'infeasible', (data, plan)
        else:
            assert plan['status'] == 'optimal', (data, plan)
            close(plan['cost'], expected)
            reachable += 1
    assert 0 < reachable < 96
    print(f'PASS exact rational oracle: {reachable} feasible, {96 - reachable} infeasible')


def check_cli():
    def invoke(path, code):
        process = subprocess.run([sys.executable, '-B', str(ROOT / 'project.py'), str(path), '--compare'],
                                 capture_output=True, timeout=15)
        assert process.returncode == code, (process.returncode, process.stderr, process.stdout)
        return json.loads(process.stdout)

    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / 'sample.json'
        path.write_text('{"lots":[],"orders":[],"orders":[]}', encoding='utf-8')
        assert invoke(path, 2)['status'] == 'invalid_input'
        path.write_text(json.dumps(dict(DEMO, lots=[])), encoding='utf-8')
        close(invoke(path, 3)['joint']['shortfall_kg'], 200)
        (path.parent / 'lots.csv').write_text(
            'id,kind,limit_kg,cost_per_kg,yield,A_min,A_max\nL,stock,80,2,0.5,0.01,0.02\n', encoding='utf-8')
        (path.parent / 'orders.csv').write_text(
            'id,demand_kg,A_min,A_max\nO,40,0,0.02\n', encoding='utf-8')
        close(invoke(path.parent, 0)['joint']['cost'], 160)
    print('PASS real CLI input errors, infeasible JSON and CSV with yield')


if __name__ == '__main__':
    check_plans()
    check_bounds()
    check_invalid()
    check_oracle()
    check_cli()
    print('BLEND_PLAN_SELFCHECK_OK')
