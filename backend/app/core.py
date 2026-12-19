"""Domain rules and persistent storage. Independent of MQTT/FastAPI."""
import json
import math
import sqlite3
import time
import uuid
from threading import RLock

DEVICES = ('climate', 'power', 'security')
DEFAULTS = {'climate': {'normal_interval_ms': 5000, 'alarm_interval_ms': 2000, 'threshold': 27.0},
            'power': {'normal_interval_ms': 5000, 'alarm_interval_ms': 2000, 'threshold': 12.0}}
STALE = 25
VOLTAGE = 230


def number(x, lo, hi):
    if type(x) not in (int, float) or not math.isfinite(x) or not lo <= x <= hi:
        raise ValueError(f'expected number in [{lo}, {hi}]')
    return float(x)


def validate_config(cfg, device):
    if device not in DEFAULTS or not isinstance(cfg, dict) or set(cfg) != set(DEFAULTS[device]):
        raise ValueError('expected normal_interval_ms, alarm_interval_ms, threshold for climate/power')
    n, a = cfg['normal_interval_ms'], cfg['alarm_interval_ms']
    if type(n) is not int or type(a) is not int or not 2000 <= a < n <= 20000:
        raise ValueError('2000 <= alarm_interval_ms < normal_interval_ms <= 20000')
    threshold = number(cfg['threshold'], -40 if device == 'climate' else 0, 80 if device == 'climate' else 20)
    return {'normal_interval_ms': n, 'alarm_interval_ms': a, 'threshold': threshold}


class Room:
    def __init__(self, path, publish=lambda *args: False, clock=time.time):
        self.lock, self.publish, self.clock = RLock(), publish, clock
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript('''
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS telemetry(
          device TEXT, boot_id TEXT, seq INTEGER, uptime_ms INTEGER, ts REAL,
          temperature_c REAL, humidity_pct REAL, current_a REAL, power_w REAL,
          energy_kwh REAL, motion INTEGER, interval_ms INTEGER, mode TEXT,
          PRIMARY KEY(device,boot_id,seq));
        CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, ts REAL, code TEXT, severity TEXT, detail TEXT);
        CREATE TABLE IF NOT EXISTS commands(id TEXT PRIMARY KEY, ts REAL, payload TEXT, status TEXT, ack_ts REAL);
        CREATE TABLE IF NOT EXISTS configurations(id TEXT PRIMARY KEY, device TEXT, ts REAL, payload TEXT, status TEXT, ack_ts REAL);
        CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT);
        ''')
        self.db.commit()
        self.latest = {}  # never treat persisted readings as live on restart
        self.online = {d: False for d in DEVICES}
        self.armed = self._setting('armed', True)
        self.energy = self._setting('energy', 0.0)
        self.fan = False
        self.actual = None
        self.conditions = {}
        self.status = 'UNKNOWN'
        self.desired = None
        self.pending = None
        self.invalid = 0
        self.duplicates = 0
        self.db.execute("UPDATE commands SET status='INTERRUPTED' WHERE status='PENDING'")
        self.db.commit()

    def _setting(self, key, default):
        row = self.db.execute('SELECT value FROM settings WHERE key=?', (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def _save(self, key, value):
        self.db.execute('INSERT OR REPLACE INTO settings VALUES(?,?)', (key,json.dumps(value)))

    def event(self, code, severity, detail=''):
        self.db.execute('INSERT INTO events(ts,code,severity,detail) VALUES(?,?,?,?)',
                        (self.clock(),code,severity,detail))
        self.db.commit()

    def availability(self, device, online):
        with self.lock:
            if device not in DEVICES: return
            if not online:
                self.online[device] = False
                if device == 'security':
                    self.actual = None
                    if self.pending:
                        self.db.execute("UPDATE commands SET status='INTERRUPTED' WHERE id=? AND status='PENDING'", (self.pending[0],))
                        self.db.commit()
                    self.pending = None
                self.evaluate()
            # Retained 'online' alone does not establish freshness.

    def fresh(self, device, now=None):
        now = self.clock() if now is None else now
        row = self.latest.get(device)
        return bool(self.online[device] and row and 0 <= now-row['ts'] <= STALE)

    def ingest(self, device, data):
        with self.lock:
            try:
                if device not in DEVICES or not isinstance(data, dict) or data['device_id'] != device:
                    raise ValueError('device mismatch')
                boot, seq, uptime = data['boot_id'], data['seq'], data['uptime_ms']
                if not isinstance(boot,str) or not 1 <= len(boot) <= 64 or type(seq) is not int or seq < 0 or type(uptime) is not int or uptime < 0:
                    raise ValueError('invalid identifiers')
                row = dict(device=device, boot_id=boot, seq=seq, uptime_ms=uptime, ts=self.clock(), temperature_c=None, humidity_pct=None,
                           current_a=None, power_w=None, energy_kwh=None, motion=None, interval_ms=None, mode=None)
                if device in DEFAULTS:
                    row['interval_ms'] = int(number(data['interval_ms'], 2000, 20000))
                    if data['mode'] not in ('NORMAL','FAST'): raise ValueError('invalid mode')
                    row['mode'] = data['mode']
                else:
                    row['mode'] = 'EVENT'
                if device == 'climate':
                    row['temperature_c'] = number(data['temperature_c'], -40, 80)
                    row['humidity_pct'] = number(data['humidity_pct'], 0, 100)
                elif device == 'power':
                    row['current_a'] = number(data['current_a'], 0, 20)
                    row['power_w'] = row['current_a'] * VOLTAGE
                else:
                    if type(data['motion']) is not bool: raise ValueError('motion must be boolean')
                    row['motion'] = int(data['motion'])
            except (ValueError, KeyError, TypeError, OverflowError):
                self.invalid += 1
                return False
            prev = self.latest.get(device)
            if self.db.execute('SELECT 1 FROM telemetry WHERE device=? AND boot_id=? AND seq=?', (device,boot,seq)).fetchone() or (prev and prev['boot_id']==boot and seq<=prev['seq']):
                self.duplicates += 1
                return False
            if device == 'power':
                # Left rectangle; never extrapolate across disconnects/reboots/long gaps.
                if prev and self.fresh(device, row['ts']) and prev['boot_id']==boot:
                    dt = row['ts'] - prev['ts']
                    if 0 < dt <= STALE:
                        self.energy += prev['power_w'] * dt / 3_600_000
                row['energy_kwh'] = self.energy
                self._save('energy',self.energy)
            if device=='security' and (not prev or not self.fresh(device) or prev['boot_id']!=boot):
                self.actual = None
            keys = list(row)
            self.db.execute('INSERT INTO telemetry('+','.join(keys)+') VALUES('+','.join('?' for _ in keys)+')', tuple(row.values()))
            self.db.commit()
            self.latest[device] = row
            self.online[device] = True
            self.evaluate()
            return True

    def set_armed(self, armed):
        with self.lock:
            self.armed = armed
            self._save('armed', armed)
            self.event('MODE_CHANGED','INFO','ARMED' if armed else 'MAINTENANCE')
            self.evaluate()

    def evaluate(self):
        with self.lock:
            c = self.latest.get('climate', {}) if self.fresh('climate') else {}
            p = self.latest.get('power', {}) if self.fresh('power') else {}
            s = self.latest.get('security', {}) if self.fresh('security') else {}
            t,h,i,m = c.get('temperature_c'),c.get('humidity_pct'),p.get('current_a'),s.get('motion')
            if t is not None:
                if t >= 27: self.fan = True
                elif t <= 24: self.fan = False
            else:
                self.fan = True  # fail-safe cooling if climate data missing
            flags = {
                'HIGH_TEMPERATURE': (t is not None and 27 <= t < 35,'WARNING'),
                'CRITICAL_TEMPERATURE': (t is not None and t >= 35,'CRITICAL'),
                'HUMIDITY_OUTSIDE_RANGE': (h is not None and not 40 <= h <= 60,'WARNING'),
                'HIGH_CURRENT': (i is not None and 12 <= i < 16,'WARNING'),
                'OVERLOAD': (i is not None and i >= 16,'CRITICAL'),
                'UNAUTHORIZED_MOTION': (bool(m) and self.armed,'CRITICAL'),
                'MAINTENANCE_MOTION': (bool(m) and not self.armed,'INFO'),
                'COMBINED_LOAD': (t is not None and i is not None and t>=27 and i>=12,'WARNING'),
            }
            for d in DEVICES:
                flags['OFFLINE_'+d.upper()] = (not self.fresh(d),'WARNING')
            for key, (active, severity) in flags.items():
                before = self.conditions.get(key,False)
                if active and not before: self.event(key,severity,'active')
                elif before and not active: self.event(key+'_CLEARED','INFO','cleared')
                self.conditions[key] = active
            alarm = any(active and severity=='CRITICAL' for active,severity in flags.values())
            warn = any(active and severity=='WARNING' for active,severity in flags.values())
            self.status = 'CRITICAL' if alarm else 'WARNING' if warn else 'NORMAL'
            self.desired = {'fan': self.fan, 'alarm': alarm, 'status': self.status}
            self.dispatch()

    def dispatch(self):
        if not self.fresh('security') or self.desired is None: return
        now = self.clock()
        if self.pending:
            cid, sent, payload = self.pending
            if now-sent < 10: return
            self.db.execute("UPDATE commands SET status='TIMEOUT' WHERE id=? AND status='PENDING'", (cid,))
            self.db.commit()
            self.event('COMMAND_TIMEOUT','WARNING',cid)
            self.pending = None
        if self.actual == self.desired: return
        cid = uuid.uuid4().hex
        payload = {'command_id':cid, **self.desired}
        if self.publish('serverroom/security/commands', payload, False):
            self.db.execute('INSERT INTO commands VALUES(?,?,?,?,NULL)', (cid,now,json.dumps(payload),'PENDING'))
            self.db.commit()
            self.pending = (cid, now, self.desired.copy())

    def ack(self, data):
        with self.lock:
            if not isinstance(data,dict) or not self.pending or data.get('command_id') != self.pending[0]: return False
            cid, _, desired = self.pending
            actual = {k:data.get(k) for k in desired}
            ok = actual == desired and type(actual['fan']) is bool and type(actual['alarm']) is bool
            self.db.execute('UPDATE commands SET status=?,ack_ts=? WHERE id=?', ('ACKNOWLEDGED' if ok else 'MISMATCH',self.clock(),cid))
            self.db.commit()
            self.pending = None
            self.actual = actual if ok else None
            if not ok: self.event('COMMAND_MISMATCH','WARNING',cid)
            self.dispatch()
            return ok

    def configure(self, device, cfg):
        with self.lock:
            cfg = validate_config(cfg,device)
            cid = uuid.uuid4().hex
            payload = {'config_id':cid,**cfg}
            self.db.execute("UPDATE configurations SET status='SUPERSEDED' WHERE device=? AND status='PENDING'", (device,))
            self.db.execute('INSERT INTO configurations VALUES(?,?,?,?,?,NULL)', (cid,device,self.clock(),json.dumps(payload),'PENDING'))
            self._save('config_'+device,payload)
            self.db.commit()
            self.publish(f'serverroom/{device}/config',payload,True)
            return payload

    def sync_configs(self):
        with self.lock:
            for device in DEFAULTS:
                cfg = self._setting('config_'+device,None)
                if cfg: self.publish(f'serverroom/{device}/config',cfg,True)

    def config_ack(self, device, data):
        with self.lock:
            if not isinstance(data,dict) or device not in DEFAULTS: return False
            expected = self._setting('config_'+device,None)
            if not expected or data.get('config_id') != expected['config_id']: return False
            ok = data.get('applied') is True and all(data.get(k)==v for k,v in expected.items())
            self.db.execute('UPDATE configurations SET status=?,ack_ts=? WHERE id=?', ('ACKNOWLEDGED' if ok else 'REJECTED', self.clock(),expected['config_id']))
            self.db.commit()
            return ok

    def tick(self):
        with self.lock:
            self.evaluate()

    def snapshot(self):
        with self.lock:
            return {'status':self.status, 'armed':self.armed,'desired':self.desired,'actual':self.actual if self.fresh('security') else None,
                    'energy_kwh':self.energy,'conditions':[k for k,v in self.conditions.items() if v],
                    'devices':{d:{'online':self.fresh(d),'last':self.latest.get(d)} for d in DEVICES},
                    'configurations':{d:self._setting('config_'+d,DEFAULTS[d]) for d in DEFAULTS}}

    def rows(self, table, limit=1000):
        if table not in ('telemetry','events','commands','configurations'): raise ValueError('invalid table')
        with self.lock:
            order = 'ts DESC, rowid DESC'
            return [dict(row) for row in self.db.execute(f'SELECT * FROM {table} ORDER BY {order} LIMIT ?', (limit,))]

    def close(self):
        with self.lock: self.db.close()
