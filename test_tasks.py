"""Sequential Tasks API probes. Live task creation requires --live."""
import argparse
import getpass
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--live', action='store_true')
    args = parser.parse_args()
    project = os.environ.get('MOSS_PROJECT_ID') or input('Project ID: ').strip()
    key = os.environ.get('MOSS_PROJECT_KEY') or getpass.getpass('Project key (hidden): ')
    if not project or not key:
        raise SystemExit('Both credentials are required.')
    folder = Path(__file__).parent / 'results' / ('tasks-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ'))
    folder.mkdir(parents=True, exist_ok=True)
    sequence = 0

    def request(label, method, route, payload=None):
        nonlocal sequence
        sequence += 1
        record = {'case': label, 'utc': datetime.now(timezone.utc).isoformat(), 'method': method, 'route': route, 'request': payload}
        start = time.perf_counter()
        req = urllib.request.Request('https://inference.moss.dev/v1' + route,
            data=json.dumps(payload).encode() if payload is not None else None,
            headers={'Authorization': f'Bearer {project}:{key}', 'Content-Type': 'application/json'}, method=method)
        try:
            try:
                response = urllib.request.urlopen(req, timeout=30)
            except urllib.error.HTTPError as error:
                response = error
            with response:
                record['status'] = response.status
                raw = response.read().decode('utf-8', errors='replace')
                try:
                    record['response'] = json.loads(raw)
                except json.JSONDecodeError:
                    record['response'] = raw
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            record['transport_error'] = str(error)
        record['elapsed_ms'] = round((time.perf_counter() - start) * 1000, 2)
        # Redact before serializing so special characters in a credential are handled.
        def redact(value):
            if isinstance(value, str):
                return value.replace(key, '[REDACTED_KEY]').replace(project, '[REDACTED_PROJECT]')
            if isinstance(value, dict):
                return {redact(k): redact(v) for k, v in value.items()}
            if isinstance(value, list):
                return [redact(v) for v in value]
            return value
        (folder / f'{sequence:03d}-{label}.json').write_text(json.dumps(redact(record), indent=2), encoding='utf-8')
        print(f"{label}: HTTP {record.get('status', 'unavailable')}")
        if 'transport_error' in record or record['status'] in (401, 402, 403, 429):
            raise RuntimeError('Resolve connectivity/authentication/credits/throttling. A submitted task may still exist')
        return record['status'], record.get('response')

    def route_for(body):
        if not isinstance(body, dict) or not isinstance(body.get('id'), str) or not body['id']:
            raise RuntimeError('Missing task ID; inspect response and portal')
        return '/tasks/' + urllib.parse.quote(body['id'], safe='')

    def poll(route, seconds=100):
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            status, body = request('poll', 'GET', route)
            if status != 200 or not isinstance(body, dict):
                raise RuntimeError('Unexpected polling response')
            if body.get('status') in {'completed', 'failed', 'cancelled'}:
                return body
            time.sleep(3)
        return None

    base = {'goal': 'Read the heading on https://example.com and report it.', 'model': 'moss-fast',
            'environment': {'type': 'browser', 'start_url': 'https://example.com'},
            'limits': {'max_runtime_seconds': 60, 'max_cost_usd': 0.05}}
    invalid = [
        ('invalid_environment', {**base, 'environment': {'type': 'invalid-work-sample'}}),
        ('runtime_below_minimum', {**base, 'limits': {'max_runtime_seconds': 59, 'max_cost_usd': 0.05}}),
        ('budget_below_minimum', {**base, 'limits': {'max_runtime_seconds': 60, 'max_cost_usd': 0}}),
    ]
    try:
        for label, payload in invalid:
            status, body = request(label, 'POST', '/tasks', payload)
            if 200 <= status < 300:
                route = route_for(body)
                request('cancel_unexpected_task', 'POST', route + '/cancel', {})
                poll(route, 60)
                raise RuntimeError('Invalid request accepted; cancellation requested; review evidence')
        if args.live:
            schema = {'type': 'object', 'properties': {'heading': {'type': 'string'}}, 'required': ['heading']}
            for label, payload in [('schema_task', {**base, 'output_schema': schema}), ('cancel_task', base)]:
                status, body = request(label, 'POST', '/tasks', payload)
                if not 200 <= status < 300:
                    raise RuntimeError('Task creation rejected; inspect evidence')
                route = route_for(body)
                if status != 202:
                    request('cancel_unexpected_task', 'POST', route + '/cancel', {})
                    poll(route, 60)
                    raise RuntimeError('Creation returned unexpected success status instead of 202')
                if label == 'cancel_task':
                    request('cancel', 'POST', route + '/cancel', {})
                else:
                    request('files_immediately_after_creation', 'GET', route + '/files')
                final = poll(route)
                if final is None:
                    request('cancel_after_local_deadline', 'POST', route + '/cancel', {})
                    final = poll(route, 60)
                if final is None:
                    raise RuntimeError('Cancellation not confirmed')
                request('files_after_terminal', 'GET', route + '/files')
                request('cancel_terminal_task', 'POST', route + '/cancel', {})
                request('read_after_terminal_cancel', 'GET', route)
                print(f"{label}: {final.get('status')}; inspect result, verification, error, usage.")
    except (RuntimeError, KeyboardInterrupt) as error:
        print(f'Stopped: {error}. Check portal for active tasks before rerunning.')
        raise SystemExit(1)
    finally:
        print(f'Evidence: {folder}')


if __name__ == '__main__':
    main()
