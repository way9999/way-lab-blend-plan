"""Input contract shared by the CSV and JSON front ends and the Python API."""
import csv
import json
import math
from pathlib import Path


LOT_FIELDS = ('id', 'kind', 'limit_kg', 'cost_per_kg', 'yield')
ORDER_FIELDS = ('id', 'demand_kg')


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f'duplicate JSON key: {key}')
        result[key] = value
    return result


def _table(path, fields, intervals):
    with path.open(encoding='utf-8-sig', newline='') as stream:
        reader = csv.reader(stream, strict=True)
        header = next(reader, [])
        if len(set(header)) != len(header) or not set(fields) <= set(header):
            raise ValueError(f'{path.name}: duplicate or missing columns, require {fields}')
        extra = set(header).difference(fields)
        names = sorted(k[:-4] for k in extra if k.endswith('_min'))
        if extra != {name + suffix for name in names for suffix in ('_min', '_max')}:
            raise ValueError(f'{path.name}: expected paired COMPONENT_min, COMPONENT_max columns')
        for values in reader:
            if not values:
                continue
            if len(values) != len(header):
                raise ValueError(f'{path.name} line {reader.line_num}: wrong column count')
            row = dict(zip(header, values))
            try:
                item = {f: row[f] if f in ('id', 'kind') else float(row[f]) for f in fields}
                pairs = {}
                for name in names:
                    low, high = row[name + '_min'], row[name + '_max']
                    if intervals == 'spec' and low == high == '':
                        continue
                    pairs[name] = [float(low), float(high)]
            except ValueError as exc:
                raise ValueError(f'{path.name} line {reader.line_num}: expected a number') from exc
            item[intervals] = pairs
            yield item


def read_input(path: Path) -> dict:
    if path.is_dir():
        return {'lots': list(_table(path / 'lots.csv', LOT_FIELDS, 'assay')),
                'orders': list(_table(path / 'orders.csv', ORDER_FIELDS, 'spec'))}
    with path.open(encoding='utf-8-sig') as stream:
        return json.load(stream, object_pairs_hook=_unique)


def _number(x, label):
    if type(x) not in (int, float) or x < 0 or x > 1e100 or not math.isfinite(x):
        raise ValueError(f'{label} must be a finite nonnegative number up to 1e100')
    return x


def _name(value):
    return isinstance(value, str) and value and value == value.strip() and value.isprintable()


def _records(rows, fields, intervals):
    if not isinstance(rows, list):
        raise ValueError(f'expected a list of records with {intervals}')
    ids = set()
    required = {*fields, intervals}
    for index, row in enumerate(rows):
        if not isinstance(row, dict) or row.keys() != required:
            raise ValueError(f'{intervals} record {index + 1}: expected {sorted(required)}')
        key = row['id']
        if not _name(key) or key in ids:
            raise ValueError(f'invalid or duplicate id in {intervals} record {index + 1}')
        ids.add(key)
        bounds = row[intervals]
        if not isinstance(bounds, dict) or not bounds:
            raise ValueError(f'{key}: expected nonempty {intervals}')
        for name, pair in bounds.items():
            if not _name(name) or not isinstance(pair, list) or len(pair) != 2:
                raise ValueError(f'{key}: expected a component and [min, max]')
            lo, hi = (_number(x, f'{key}.{name}') for x in pair)
            if not lo <= hi <= 1:
                raise ValueError(f'{key}.{name}: need 0 <= min <= max <= 1')
        if math.fsum(v[0] for v in bounds.values()) > 1:
            raise ValueError(f'{key}: minimum mass fractions exceed 1')
        yield row


def validate(data):
    if not isinstance(data, dict) or data.keys() != {'lots', 'orders'}:
        raise ValueError('expected lots and orders')
    needed = set()
    for order in _records(data['orders'], ORDER_FIELDS, 'spec'):
        if not _number(order['demand_kg'], 'demand_kg'):
            raise ValueError('demand_kg must be positive')
        needed.update(order['spec'])
    for lot in _records(data['lots'], LOT_FIELDS, 'assay'):
        if lot['kind'] not in ('stock', 'purchase'):
            raise ValueError('kind must be stock or purchase')
        _number(lot['limit_kg'], 'limit_kg')
        _number(lot['cost_per_kg'], 'cost_per_kg')
        if not 0 < _number(lot['yield'], 'yield') <= 1:
            raise ValueError('yield must be in (0, 1]')
        missing = needed.difference(lot['assay'])
        if missing:
            raise ValueError(f"{lot['id']}: missing assay for {sorted(missing)}")
