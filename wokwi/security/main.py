# MicroPython; generated into each node by scripts/setup.py
import network, time, json, os, ubinascii
from machine import Pin, ADC, PWM
from umqtt.simple import MQTTClient

DEVICE = 'security'
PASSWORD = '469f567b858f1ed4397ba61740c305d52ceb'
BROKER = 'host.wokwi.internal'
BASE = ('serverroom/'+DEVICE+'/').encode()
BOOT = ubinascii.hexlify(os.urandom(8)).decode()
START = time.ticks_ms()
seq = 0
normal_interval = 5000
alarm_interval = 2000
threshold = 27.0 if DEVICE=='climate' else 12.0
last_config = None
client = None
if DEVICE=='climate':
    import dht
    sensor=dht.DHT22(Pin(15))
elif DEVICE=='power':
    sensor=ADC(Pin(34))
    sensor.atten(ADC.ATTN_11DB)
else:
    pir=Pin(27,Pin.IN)
    fan=Pin(25,Pin.OUT,value=0)
    green=Pin(26,Pin.OUT,value=0)
    red=Pin(33,Pin.OUT,value=0)
    buzzer=PWM(Pin(32),freq=1800,duty=0)


def pub(kind, data):
    client.publish(BASE+kind,json.dumps(data).encode(),qos=1)


def callback(topic, payload):
    # Avoid QoS1 publish inside callback: process queued ACKs in the main loop.
    global normal_interval, alarm_interval, threshold, last_config
    try:
        data=json.loads(payload)
        if topic==BASE+b'config' and DEVICE!='security':
            cid=data['config_id']; n=data['normal_interval_ms']; a=data['alarm_interval_ms']; t=data['threshold']
            lo,hi=(-40,80) if DEVICE=='climate' else (0,20)
            ok=type(n) is int and type(a) is int and 2000<=a<n<=20000 and type(t) in (float,int) and lo<=t<=hi
            if ok:
                normal_interval,alarm_interval,threshold=n,a,t
                last_config=cid
            replies.append((b'config_ack',{'config_id':cid,'applied':ok,'normal_interval_ms':normal_interval,'alarm_interval_ms':alarm_interval,'threshold':threshold}))
        elif topic==BASE+b'commands' and DEVICE=='security':
            if type(data['fan']) is not bool or type(data['alarm']) is not bool or data['status'] not in ('NORMAL','WARNING','CRITICAL'):
                raise ValueError('invalid command')
            fan.value(int(data['fan']))
            green.value(int(data['status']=='NORMAL'))
            red.value(int(data['status']!='NORMAL'))
            buzzer.duty(256 if data['alarm'] else 0)
            replies.append((b'state',{'command_id':data['command_id'],'fan':bool(fan.value()),'alarm':data['alarm'],'status':data['status']}))
    except Exception as exc:
        print('invalid message:',exc)


def send(values):
    global seq
    msg={'device_id':DEVICE,'boot_id':BOOT,'seq':seq,'uptime_ms':max(0,time.ticks_diff(time.ticks_ms(),START))}
    msg.update(values)
    seq+=1
    pub(b'telemetry',msg)
    print(json.dumps(msg))

wlan=network.WLAN(network.STA_IF)
wlan.active(True)
while True:
    try:
        if not wlan.isconnected():
            wlan.connect('Wokwi-GUEST','')
            deadline=time.ticks_add(time.ticks_ms(),20000)
            while not wlan.isconnected():
                if time.ticks_diff(deadline,time.ticks_ms())<=0: raise OSError('wifi timeout')
                time.sleep_ms(250)
        replies=[]
        client=MQTTClient(DEVICE,BROKER,port=1883,user=DEVICE,password=PASSWORD,keepalive=30)
        client.set_last_will(BASE+b'availability',b'offline',retain=True,qos=1)
        client.set_callback(callback)
        client.connect()
        client.subscribe(BASE+(b'commands' if DEVICE=='security' else b'config'),qos=1)
        client.publish(BASE+b'availability',b'online',qos=1,retain=True)
        last_sample=None; last_send=None; last_ping=time.ticks_ms(); last_motion=None; last_mode=None
        while True:
            client.check_msg()
            while replies:
                kind,data=replies.pop(0); pub(kind,data)
            now=time.ticks_ms()
            if DEVICE=='security':
                motion=bool(pir.value())
                if motion!=last_motion or last_send is None or time.ticks_diff(now,last_send)>=5000:
                    send({'motion':motion}); last_send=now; last_motion=motion
            else:
                if last_sample is None or time.ticks_diff(now,last_sample)>=2000:
                    last_sample=now
                    if DEVICE=='climate':
                        sensor.measure(); value=sensor.temperature()
                        readings={'temperature_c':value,'humidity_pct':sensor.humidity()}
                    else:
                        value=round(sensor.read_u16()/65535*20,3)
                        readings={'current_a':value}
                mode='FAST' if value>=threshold else 'NORMAL'
                interval=alarm_interval if mode=='FAST' else normal_interval
                if last_send is None or last_mode!=mode or time.ticks_diff(now,last_send)>=interval:
                    readings.update({'mode':mode,'interval_ms':interval})
                    send(readings); last_send=now; last_mode=mode
            if time.ticks_diff(now,last_ping)>=10000:
                client.ping(); last_ping=now
            time.sleep_ms(100)
    except Exception as exc:
        print('connection/sensor error:',repr(exc))
        try: client.disconnect()
        except Exception: pass
        time.sleep(3)
