"""Interactive local console. Requires only Python's standard library."""
import argparse
import json
from pathlib import Path
import secrets
from .controller import Controller, FileNotifier, Limit, MemoryHardware


def main(argv=None):
    parser = argparse.ArgumentParser(prog='teststation safe-hold-demo', description=__doc__)
    parser.add_argument('--data-dir', type=Path, default=Path('data/safe-hold'))
    args = parser.parse_args(argv)
    pending = {}

    def authorize(operator, token, incident):
        return pending.pop(token, None) == (operator, incident)

    hw = MemoryHardware()
    pins = {'motor_enable': False, 'heater_enable': False, 'brake_engaged': True}
    station = Controller(hw, FileNotifier(args.data_dir / 'human-inbox.jsonl'),
        args.data_dir, {'temperature': Limit(0, 80)}, pins, authorize)
    station.sample('temperature', 25)
    print('SAFE-HOLD DEMO | Temperature limits: 0 to 80 C (inclusive)')
    print('Commands: on, off, read <number>, trip, status, release, retry, quit')
    print('Try: on -> trip -> on (blocked) -> read 25 -> release -> status')
    try:
        while True:
            try:
                command = input('safe-hold> ').strip().split()
                if not command:
                    continue
                action = command[0].lower()
                if action == 'quit':
                    break
                if action in ('on', 'off'):
                    station.set_output(action == 'on')
                elif action == 'read' and len(command) == 2:
                    station.sample('temperature', float(command[1]))
                elif action == 'trip':
                    station.sample('temperature', 95)
                elif action == 'retry':
                    station.retry_safety()
                elif action == 'release':
                    incident = station.status()['incident']
                    if incident is None:
                        raise RuntimeError('No active hold')
                    operator = input('Human operator name: ').strip()
                    phrase = 'RELEASE ' + incident['id']
                    print('Inspect hardware and resolve the breach. To approve, type: ' + phrase)
                    if input('Approval: ') != phrase:
                        raise PermissionError('Approval cancelled')
                    token = secrets.token_urlsafe(32)
                    pending[token] = (operator, incident['id'])
                    try:
                        station.release(operator, token)
                    finally:
                        pending.pop(token, None)
                elif action != 'status':
                    print('Unknown command; use on, off, read <number>, trip, status, release, retry, quit')
                    continue
                print(json.dumps(dict(**station.status(), outputs_enabled=hw.outputs_enabled,
                                      pins=hw.pins), indent=2))
            except (EOFError, KeyboardInterrupt):
                break
            except Exception as exc:
                print(f'BLOCKED / ERROR: {exc}')
    finally:
        hw.stop_outputs()
        hw.set_safe_pins(pins)
        print('Demo ended with outputs off and pins safe.')


if __name__ == '__main__':
    main()
