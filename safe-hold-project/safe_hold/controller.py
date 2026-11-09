from dataclasses import dataclass
from datetime import datetime, timezone
import json
import math
from pathlib import Path
from threading import RLock
from typing import Protocol, Mapping
from uuid import uuid4


def now():
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class Limit:
    minimum: float
    maximum: float

    def __post_init__(self):
        if not (math.isfinite(self.minimum) and math.isfinite(self.maximum)
                and self.minimum <= self.maximum):
            raise ValueError('Limits must be finite and ordered')

    def accepts(self, value):
        return value is not None and math.isfinite(value) and self.minimum <= value <= self.maximum


class Hardware(Protocol):
    """Methods complete the action before returning, or raise."""
    def stop_outputs(self) -> None: ...
    def set_safe_pins(self, pins: Mapping[str, bool]) -> None: ...
    def set_output(self, enabled: bool) -> None: ...


class Notifier(Protocol):
    def notify(self, details: dict) -> None: ...


class MemoryHardware:
    def __init__(self):
        self.outputs_enabled = False
        self.pins = {}

    def stop_outputs(self):
        self.outputs_enabled = False

    def set_safe_pins(self, pins):
        self.pins = dict(pins)

    def set_output(self, enabled):
        self.outputs_enabled = enabled


class FileNotifier:
    """Demo notification: terminal alert plus persistent human inbox."""
    def __init__(self, path):
        self.path = Path(path)

    def notify(self, details):
        message = json.dumps(details, allow_nan=False)
        print('\n*** HUMAN ACTION REQUIRED ***\n' + message, flush=True)
        with self.path.open('a', encoding='utf-8') as stream:
            stream.write(message + '\n')


class Controller:
    """Latched hold; inject authorize(operator, credential, incident_id).

    Authorization defaults to deny. Integration must verify human identity
    and approval through a trusted service. Use one controller per hardware
    and data directory. Do not expose adapters to untrusted callers.
    """
    def __init__(self, hardware, notifier, data_dir, limits, safe_pins, authorize=None):
        if not limits:
            raise ValueError('At least one limit is required')
        self._hardware, self._notifier = hardware, notifier
        self._authorize = authorize or (lambda *_: False)
        self._limits, self._safe_pins = dict(limits), dict(safe_pins)
        self._dir = Path(data_dir)
        self._dir.mkdir(parents=True, exist_ok=True)
        self._latch = self._dir / 'hold-latch.json'
        self._lock = RLock()
        self._state, self._incident = 'SAFE_HOLD', None
        self._readings, self._events = {}, []
        self._delivery_errors = []
        self._safety_errors = self._secure()
        if self._latch.exists():
            try:
                saved = json.loads(self._latch.read_text(encoding='utf-8'))
                self._incident = dict(id=saved['id'], detected_at=saved['detected_at'])
            except Exception:
                pass  # Corrupt latch still means hold.
            self._trip('startup', None, 'Persisted Safe-Hold requires human release')
        elif self._safety_errors:
            self._trip('startup', None, 'Could not establish safe hardware state')
        else:
            self._state = 'READY'
            self._log('startup_safe')

    def _log(self, event, **details):
        self._events.append(dict(time=now(), event=event, **details))

    def _secure(self):
        errors = []
        for name, action in (('stop_outputs', self._hardware.stop_outputs),
                ('set_safe_pins', lambda: self._hardware.set_safe_pins(self._safe_pins))):
            try:
                action()
            except Exception as exc:
                errors.append(f'{name}: {exc}')
        return errors

    def _write_json(self, path, data):
        temporary = path.with_suffix('.tmp')
        temporary.write_text(json.dumps(data, indent=2, allow_nan=False), encoding='utf-8')
        temporary.replace(path)

    def status(self):
        with self._lock:
            return json.loads(json.dumps(dict(state=self._state, incident=self._incident,
                readings=self._readings, safety_errors=self._safety_errors,
                delivery_errors=self._delivery_errors)))

    def set_output(self, enabled):
        with self._lock:
            if self._state == 'SAFE_HOLD':
                raise RuntimeError('Outputs are locked during Safe-Hold')
            if enabled and not self._all_safe():
                raise RuntimeError('Supply in-limit readings for every sensor first')
            try:
                self._hardware.set_output(bool(enabled))
            except Exception:
                self._trip('hardware', None, 'Output command failed')
                raise
            self._log('output', enabled=bool(enabled))

    def _all_safe(self):
        return set(self._readings) == set(self._limits) and all(
            self._limits[k].accepts(v) for k, v in self._readings.items())

    def sample(self, sensor, value):
        with self._lock:
            if sensor not in self._limits:
                raise ValueError(f'Unknown sensor: {sensor}')
            value = float(value)
            self._readings[sensor] = value if math.isfinite(value) else None
            self._log('sample', sensor=sensor, value=self._readings[sensor])
            if not self._limits[sensor].accepts(value):
                self._trip(sensor, self._readings[sensor], 'Limit breach or invalid reading')

    def _trip(self, sensor, value, reason):
        # Latch BEFORE fallible I/O; attempt both hardware actions independently.
        self._state = 'SAFE_HOLD'
        self._safety_errors = self._secure()
        if self._incident is None:
            self._incident = dict(id=str(uuid4()), detected_at=now())
        self._delivery_errors = []
        try:
            self._write_json(self._latch, self._incident)
        except Exception as exc:
            self._delivery_errors.append(f'latch persistence: {exc}')
        limit = self._limits.get(sensor)
        details = dict(**self._incident, sensor=sensor, value=value, reason=reason,
            limits=vars(limit) if limit else None, state=self._state,
            safety_errors=list(self._safety_errors))
        self._log('breach', **details)
        path = self._dir / f"snapshot-{self._incident['id']}-{uuid4().hex[:8]}.json"
        details['snapshot'] = str(path.resolve())
        try:
            self._write_json(path, dict(breach=details, readings=self._readings,
                safe_pins=self._safe_pins, events=self._events))
        except Exception as exc:
            self._delivery_errors.append(f'snapshot: {exc}')
        details['delivery_errors'] = list(self._delivery_errors)
        try:
            self._notifier.notify(details)
        except Exception as exc:
            self._delivery_errors.append(f'notification: {exc}')
        self._log('hold_secured', safety_errors=self._safety_errors,
                  delivery_errors=self._delivery_errors)

    def retry_safety(self):
        with self._lock:
            if self._state != 'SAFE_HOLD':
                raise RuntimeError('No hold to secure')
            self._safety_errors = self._secure()
            self._log('safety_retry', errors=self._safety_errors)

    def release(self, operator, credential):
        with self._lock:
            if self._state != 'SAFE_HOLD':
                raise RuntimeError('Station is not in Safe-Hold')
            if self._safety_errors:
                raise RuntimeError('Repair hardware and retry safety before release')
            if not self._all_safe():
                raise RuntimeError('All sensors must report within limits before release')
            if not operator.strip() or not self._authorize(operator, credential, self._incident['id']):
                self._log('release_denied', operator=operator)
                raise PermissionError('Human approval required')
            self._log('human_release', operator=operator, incident_id=self._incident['id'])
            # Persist audit before removing the latch. Failure leaves hold active.
            self._write_json(self._dir / f"release-{self._incident['id']}.json", self._events)
            self._latch.unlink(missing_ok=True)
            self._state, self._incident = 'READY', None
            self._delivery_errors = []
            # No automatic restart: outputs and pins remain safe.
