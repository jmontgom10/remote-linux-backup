"""Throttle a single rclone process through authenticated loopback RPC."""
import base64, bisect, http.client, json, os, secrets, subprocess, time
from datetime import datetime, timezone
from guard import sensors, check

LEVELS = (8,6,5,4,3,2,1)
LIMITS = (60,64,67,69,71,73)
MIB = 1024**2

class Controller:
    def __init__(self):
        self.index = 2
        self.cool = None

    def update(self, temp, now):
        check(0 < temp < 75, f'CPU {temp} C')
        target = bisect.bisect_right(LIMITS,temp)
        reason = 'hold'
        if target > self.index:
            self.index = target
            self.cool = None
            reason = 'heat'
        elif self.index and temp <= LIMITS[self.index-1]-2:
            if self.cool is None:
                self.cool = now
            if now-self.cool >= 60:
                self.index -= 1
                self.cool = None
                reason = 'cool'
        else:
            self.cool = None
        return LEVELS[self.index], reason

def transfer(cmd, simulate=False):
    password = secrets.token_hex(24)
    env = dict(os.environ,RCLONE_RC_USER='local',RCLONE_RC_PASS=password)
    auth = base64.b64encode(('local:'+password).encode()).decode()
    def rpc(method, **params):
        conn = http.client.HTTPConnection('127.0.0.1',15572,timeout=4)
        try:
            conn.request('POST','/core/'+method,json.dumps(params),
                         {'Authorization':'Basic '+auth,'Content-Type':'application/json'})
            resp = conn.getresponse()
            check(resp.status==200, f'RPC {method} {resp.status}')
            return json.loads(resp.read())
        finally:
            conn.close()

    control = Controller()
    temp,flags = sensors(False)
    rate,_ = control.update(temp,time.monotonic())
    proc = subprocess.Popen(cmd+['--rc','--rc-addr','127.0.0.1:15572','--bwlimit',f'{rate}M'],env=env)
    start = time.monotonic()
    previous = start
    count = 0
    tick = 0
    try:
        while proc.poll() is None:
            try:
                stats = rpc('stats')
            except ConnectionError:
                if proc.poll() is not None:
                    break
                if tick or time.monotonic()-start>5:
                    raise
                time.sleep(.2)
                continue
            now = time.monotonic()
            temp,flags = sensors(False)
            check(not stats['errors'],'rclone reported errors')
            new,reason = control.update(72 if simulate and tick else temp,now)
            if new!=rate:
                rpc('bwlimit',rate=f'{new}M')
                rate = new
            check(rpc('bwlimit')['bytesPerSecond']==rate*MIB,'bandwidth mismatch')
            total = stats['bytes']
            speed = (total-count)/MIB/(now-previous)
            if tick%3==0 or reason!='hold' or simulate:
                print(datetime.now(timezone.utc).isoformat(timespec='seconds'),
                      f'CPU={temp:.2f}C limit={rate}MiB/s actual={speed:.2f}MiB/s bytes={total}',
                      flags,'USB=ok' if not simulate else 'TEST',reason if tick else 'start',flush=True)
            previous,count = now,total
            tick += 1
            try:
                proc.wait(timeout=max(.1,start+tick*10-time.monotonic()))
            except subprocess.TimeoutExpired:
                pass
        check(proc.wait()==0,'transfer failed')
        if simulate:
            check(tick>=3 and rate==2 and 1.6<speed<2.4,'live change not verified')
    finally:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()

