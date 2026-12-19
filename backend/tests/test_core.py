import pytest
from app.core import Room

@pytest.fixture
def model(tmp_path):
    now=[1000.0]; sent=[]
    r=Room(tmp_path/'room.sqlite3',lambda t,p,retain: sent.append((t,p,retain)) or True,lambda:now[0])
    yield r,now,sent
    r.close()

def sample(d,seq=0,boot='boot',**kw):
    base={'device_id':d,'boot_id':boot,'seq':seq,'uptime_ms':seq*5000}
    if d=='climate': base.update(temperature_c=23,humidity_pct=45,mode='NORMAL',interval_ms=5000)
    if d=='power': base.update(current_a=8,mode='NORMAL',interval_ms=5000)
    if d=='security': base.update(motion=False)
    return {**base,**kw}

def ingest(r,d,seq=0,**kw):
    assert r.ingest(d,sample(d,seq,**kw))

def ready(r):
    for d in ('climate','power','security'): ingest(r,d)
    assert r.ack({'command_id':r.pending[0],**r.pending[2]})

def test_normal_and_hysteresis(model):
    r,now,sent=model;ready(r)
    assert r.status=='NORMAL' and r.actual['fan'] is False
    ingest(r,'climate',1,temperature_c=29)
    assert r.desired['fan'] and r.status=='WARNING'
    assert r.ack({'command_id':r.pending[0],**r.pending[2]})
    ingest(r,'climate',2,temperature_c=25)
    assert r.desired['fan']
    ingest(r,'climate',3,temperature_c=24)
    assert not r.desired['fan']

def test_overload_and_energy(model):
    r,now,sent=model;ready(r)
    now[0]+=5;ingest(r,'power',1,current_a=18)
    assert r.energy==pytest.approx(1840*5/3_600_000)
    assert r.latest['power']['power_w']==4140 and r.status=='CRITICAL'
    assert 'OVERLOAD' in r.snapshot()['conditions']
    now[0]+=2;ingest(r,'power',2,current_a=18)
    assert sum(e['code']=='OVERLOAD' for e in r.rows('events'))==1
    r.availability('power',False); before=r.energy;now[0]+=60;ingest(r,'power',3,current_a=8)
    assert before==r.energy

def test_security(model):
    r,now,sent=model;ready(r);ingest(r,'security',1,motion=True)
    assert r.desired['alarm'] and r.status=='CRITICAL'
    r.set_armed(False)
    assert not r.desired['alarm'] and 'MAINTENANCE_MOTION' in r.snapshot()['conditions']

def test_duplicate_and_reboot(model):
    r,now,sent=model;ready(r)
    assert not r.ingest('power',sample('power'))
    assert not r.ingest('power',sample('power',1,current_a=21))
    ingest(r,'power',0,boot='new')
    assert r.duplicates==1 and r.invalid==1

def test_config(model):
    r,now,sent=model
    cfg={'normal_interval_ms':8000,'alarm_interval_ms':2000,'threshold':28.0}
    with pytest.raises(ValueError): r.configure('climate',{**cfg,'normal_interval_ms':1000})
    msg=r.configure('climate',cfg)
    assert sent[-1]==('serverroom/climate/config',msg,True)
    assert r.config_ack('climate',{**msg,'applied':True})
    assert r.rows('configurations')[0]['status']=='ACKNOWLEDGED'

def test_stale_and_retry(model):
    r,now,sent=model;ready(r);ingest(r,'power',1,current_a=18)
    cid=r.pending[0];now[0]+=11;r.tick()
    assert r.pending[0]!=cid
    assert any(c['status']=='TIMEOUT' for c in r.rows('commands'))
    now[0]+=30;r.tick();assert r.status=='WARNING' and not r.fresh('climate') and r.desired['fan']

def test_persistence(tmp_path):
    path=tmp_path/'db';now=[1000.0];r=Room(path,clock=lambda:now[0]);ingest(r,'power');now[0]+=5;ingest(r,'power',1);r.set_armed(False);energy=r.energy;r.close()
    r=Room(path,clock=lambda:now[0]);assert r.energy==energy and not r.armed and len(r.rows('telemetry'))==2 and not r.fresh('power');r.close()
