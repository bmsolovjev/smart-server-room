import csv
import io
import json
import logging
import os
import secrets
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from fastapi import FastAPI, Depends, HTTPException, Query, Security
from fastapi.responses import Response
from fastapi.security import APIKeyHeader
from pydantic import BaseModel, ConfigDict, StrictBool
from .core import Room, DEVICES, DEFAULTS

log = logging.getLogger('serverroom')
key_header = APIKeyHeader(name='X-API-Key', auto_error=False)


def auth(key=Security(key_header)):
    expected = os.getenv('SERVERROOM_API_KEY', '')
    if not expected or not secrets.compare_digest(key or '', expected):
        raise HTTPException(401, 'Invalid API key')


def create_app(db_path=None, mqtt_enabled=True):
    client = None
    connected = threading.Event()
    stop = threading.Event()

    def publish(topic, payload, retain=False):
        if client is None or not connected.is_set(): return False
        return client.publish(topic, json.dumps(payload), qos=1, retain=retain).rc == 0

    @asynccontextmanager
    async def lifespan(app):
        nonlocal client
        path = db_path or os.getenv('DB_PATH', './serverroom.sqlite3')
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        room = Room(path, publish)
        app.state.room = room
        if mqtt_enabled:
            import paho.mqtt.client as mqtt
            client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id='serverroom-backend')
            client.username_pw_set('backend', os.environ['MQTT_PASSWORD'])
            def on_connect(c, u, f, rc, props):
                if rc.is_failure:
                    log.error('MQTT connect: %s',rc); return
                c.subscribe([('serverroom/+/telemetry',1),('serverroom/+/availability',1),('serverroom/+/state',1),('serverroom/+/config_ack',1)])
                connected.set()
                room.sync_configs()
            def on_disconnect(c, u, f, rc, props):
                connected.clear()
                for d in DEVICES: room.availability(d,False)
            def on_message(c, u, msg):
                try:
                    _, dev, kind = msg.topic.split('/')
                    if dev not in DEVICES: return
                    if kind=='availability': room.availability(dev,msg.payload==b'online'); return
                    data = json.loads(msg.payload)
                    if kind=='telemetry': room.ingest(dev,data)
                    elif kind=='state' and dev=='security': room.ack(data)
                    elif kind=='config_ack': room.config_ack(dev,data)
                except Exception:
                    log.exception('Message processing failed: %s',msg.topic)
            client.on_connect, client.on_disconnect, client.on_message = on_connect, on_disconnect, on_message
            client.reconnect_delay_set(1,10)
            client.connect_async(os.getenv('MQTT_HOST','mosquitto'),1883,keepalive=30)
            client.loop_start()
        stop.clear()
        def watch():
            while not stop.wait(1):
                try: room.tick()
                except Exception: log.exception('Watchdog error')
        thread = threading.Thread(target=watch,daemon=True); thread.start()
        try: yield
        finally:
            stop.set(); thread.join()
            if client:
                client.disconnect(); client.loop_stop()
            connected.clear(); room.close()

    app = FastAPI(title='Smart Server Room',version='0.1.0', lifespan=lifespan)
    def room(): return app.state.room
    protected = [Depends(auth)]

    @app.get('/')
    def index(): return {'service':'Smart Server Room','docs':'/docs'}

    @app.get('/health')
    def health(): return {'backend':'ok','mqtt_connected':connected.is_set()}

    @app.get('/status', dependencies=protected)
    def status(): return room().snapshot()

    @app.get('/devices', dependencies=protected)
    def devices(): return room().snapshot()['devices']

    class Mode(BaseModel):
        model_config=ConfigDict(extra='forbid')
        armed: StrictBool

    class Configuration(BaseModel):
        model_config=ConfigDict(extra='forbid',strict=True)
        normal_interval_ms: int
        alarm_interval_ms: int
        threshold: float

    @app.put('/mode',dependencies=protected)
    def mode(value: Mode):
        room().set_armed(value.armed)
        return room().snapshot()

    @app.put('/devices/{device}/config',dependencies=protected)
    def config(device: str, value: Configuration):
        try: return room().configure(device,value.model_dump())
        except ValueError as exc: raise HTTPException(422,str(exc))

    @app.get('/history/{table}',dependencies=protected)
    def history(table: str, limit: int=Query(1000,ge=1,le=100000)):
        try: return room().rows(table,limit)
        except ValueError: raise HTTPException(404,'Unknown table')

    @app.get('/export/{table}.csv',dependencies=protected)
    def export(table: str, limit: int=Query(100000,ge=1,le=100000)):
        try: rows=room().rows(table,limit)
        except ValueError: raise HTTPException(404,'Unknown table')
        out=io.StringIO()
        if rows:
            writer=csv.DictWriter(out,fieldnames=list(rows[0])); writer.writeheader(); writer.writerows(reversed(rows))
        return Response(out.getvalue(),media_type='text/csv',headers={'Content-Disposition':f'attachment; filename="{table}.csv"'})

    @app.get('/metrics',include_in_schema=False)
    def metrics():
        s=room().snapshot(); lines=[]
        def add(name,value,label=''):
            if value is not None: lines.append(f'serverroom_{name}{label} {float(value)}')
        for d, device in s['devices'].items():
            label='{device="'+d+'"}'
            add('device_online',device['online'],label)
            if device['online'] and device['last']:
                for k in ('temperature_c','humidity_pct','current_a','power_w','motion','interval_ms'):
                    add(k,device['last'].get(k),label)
        add('energy_kwh',s['energy_kwh'])
        add('status',{'UNKNOWN':-1,'NORMAL':0,'WARNING':1,'CRITICAL':2}[s['status']])
        add('armed',s['armed']); add('mqtt_connected',connected.is_set())
        for k in ('fan','alarm'):
            add(k+'_on',s['actual'].get(k) if s['actual'] else None)
            add(k+'_desired',s['desired'].get(k) if s['desired'] else None)
        with room().lock:
            for row in room().db.execute('SELECT device,count(*) AS n FROM telemetry GROUP BY device'):
                add('messages_total',row['n'],'{device="'+row['device']+'"}')
            for row in room().db.execute('SELECT severity,count(*) AS n FROM events GROUP BY severity'):
                add('events_total',row['n'],'{severity="'+row['severity']+'"}')
        return Response('\n'.join(lines)+'\n',media_type='text/plain; version=0.0.4')
    return app

app = create_app(mqtt_enabled=os.getenv('MQTT_ENABLED','1')=='1')
