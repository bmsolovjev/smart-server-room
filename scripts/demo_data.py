"""Generate labeled synthetic data using the actual backend rules, WITHOUT Wokwi/MQTT."""
from pathlib import Path
import sys,csv,math
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'backend'))
from app.core import Room
now=[1796472000.0];sent=[]
r=Room(':memory:',lambda t,p,retain: sent.append((t,p,retain)) or True,lambda:now[0])
seq={d:0 for d in ('climate','power','security')};last={d:-100 for d in seq};modes={};boot='synthetic-demo'
for sec in range(181):
    now[0]=1796472000.0+sec
    temp=23+max(0, min((sec-35)*0.45,15,(145-sec)*0.35))
    amps=8+max(0,min((sec-30)*0.4,11,(135-sec)*0.4))
    motion=150<=sec<157 or 165<=sec<172
    if sec==160:r.set_armed(False)
    for d,value,threshold,extra in [('climate',temp,27,{'temperature_c':round(temp,2),'humidity_pct':45}),('power',amps,12,{'current_a':round(amps,2)}),('security',motion,0,{'motion':motion})]:
        mode='FAST' if value>=threshold else 'NORMAL'
        interval=2 if mode=='FAST' and d!='security' else 5
        if sec-last[d]>=interval or modes.get(d)!= (motion if d=='security' else mode):
            msg={'device_id':d,'boot_id':boot,'seq':seq[d],'uptime_ms':sec*1000,**extra}
            if d!='security':msg.update(mode=mode,interval_ms=interval*1000)
            r.ingest(d,msg);seq[d]+=1;last[d]=sec;modes[d]=motion if d=='security' else mode
    # Simulated device ACK (not a real MQTT delivery)
    while r.pending:
        r.ack({'command_id':r.pending[0],**r.pending[2]})
    r.tick()
for table in ('telemetry','events','commands'):
    rows=r.rows(table,100000)
    with (ROOT/'data'/f'demo_{table}.csv').open('w',newline='',encoding='utf-8') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(reversed(rows))
r.close(); print('Generated SYNTHETIC data; do not present as Wokwi measurements.')
