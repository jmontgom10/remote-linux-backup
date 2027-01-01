"""Use one temperature policy for transfer bandwidth and verification work."""
import hashlib
import signal
from contextlib import nullcontext
from tempfile import TemporaryFile
import base64, bisect, http.client, json, os, secrets, subprocess, time
from datetime import datetime, timezone
from hardware import sensors, check
import telemetry

# --- 1. Translate temperature into a speed ceiling ---
# The six boundaries split Celsius readings into seven bands. Higher indices are
# slower. At exactly 67 C, bisect_right chooses index 3 and a ceiling of 4
# MiB/s. Index 2 starts a new process at 5 MiB/s.
LEVELS = (8,6,5,4,3,2,1)
LIMITS = (60,64,67,69,71,73)
MIB = 1024**2

class Controller:
    def __init__(self):
        """Initialize the conservative starting band with no cooling credit."""
        self.index = 2
        self.cool = None

    # The caller supplies monotonic seconds. This keeps elapsed time independent
    # of clock corrections and lets tests run a minute of cooldown without
    # sleeping.
    def update(self, temp, now):
        """Return the current transfer ceiling and reason for any change."""
        check(0 < temp < 75, f'CPU {temp} C')
        target = bisect.bisect_right(LIMITS,temp)
        reason = 'hold'

        # --- React quickly to heating, slowly to cooling ---
        # Skip as many levels as necessary when heating. To regain one level,
        # all samples for a minute must stay at least two degrees below the
        # lower edge of the current band. A warmer sample cancels the waiting
        # period.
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

# Verification includes disk reads and CPU work that a network cap cannot
# control. Use the same temperature bands and cooldown, with a separate
# percentage of wall time for work. These percentages are not CPU readings.
DUTY = (100, 80, 65, 50, 35, 20, 10)


class Verification:
    period = 0.5

    def __init__(self):
        """Create a fresh comparison budget shared across successive file reads."""
        self.control = Controller()
        self.sample_at = self.log_at = 0
        self.started = None

    def sample(self, force=False):
        """Refresh the duty target and publish temperature decisions when due."""
        now = time.monotonic()
        if not force and now < self.sample_at:
            return
        temp, flags = sensors(False)
        _, reason = self.control.update(temp, now)
        self.duty = DUTY[self.control.index]
        self.sample_at = now + 3
        state = {'heat':'REDUCE','cool':'INCREASE'}.get(
            reason, 'COOLDOWN' if self.control.cool is not None else 'HOLD')
        telemetry.update(duty=self.duty, thermal=state)
        if now >= self.log_at or reason != 'hold':
            print(f'Verification CPU={temp:.2f}C duty={self.duty}% {flags} {state}', flush=True)
            self.log_at = now + 30

    def digest(self, path, report=None):
        """Read SHA-256 blocks inside the shared work and rest budget."""
        # One instance spans the batch. Opening another small file must not
        # reset either the work budget or the minute of cooling. Check between
        # blocks too, so a single multi-gigabyte file can slow down mid-read.
        if self.started is None:
            telemetry.update(phase='Hashing mirror')
        result = hashlib.sha256()
        with path.open('rb') as stream:
            while True:
                self.sample()
                now = time.monotonic()
                if self.started is None:
                    self.started = now
                if now - self.started >= self.period * self.duty / 100:
                    time.sleep(max(0, self.started + self.period - now))
                    self.started = time.monotonic()
                    self.sample()
                block = stream.read(256 * 1024)
                if not block:
                    return result.hexdigest()
                result.update(block)
                if report:
                    report(len(block))


def verify(cmd, capture=False, stdout=None):
    """Pace a comparison child and preserve its status and selected output."""
    # Keep rclone's full byte comparison and exit status. Only pause this
    # child, never the independent guard or its kernel monitoring. Spool
    # SFTP-only hash lists so a full stdout pipe cannot stall the child.
    control = Verification()
    control.sample()
    with TemporaryFile(mode='w+t', encoding='utf-8') if capture else nullcontext(stdout) as output:
        proc = telemetry.spawn(cmd, stdout=output)
        try:
            while proc.poll() is None:
                control.sample()
                work = control.period * control.duty / 100
                try:
                    proc.wait(timeout=work)
                except subprocess.TimeoutExpired:
                    if control.duty < 100:
                        proc.send_signal(signal.SIGSTOP)
                        try:
                            time.sleep(control.period - work)
                        finally:
                            proc.send_signal(signal.SIGCONT)
            status = telemetry.finish(proc)
            if status:
                raise subprocess.CalledProcessError(status, cmd)
            # A short comparison can finish between samples. Check again
            # before the caller is allowed to publish its verified marker.
            control.sample(force=True)
            if capture:
                output.seek(0)
                return output.read()
        finally:
            if proc.poll() is None:
                proc.kill()
                telemetry.finish(proc)


# --- 2. Start one controllable rclone child ---
# The argument list already contains the operation and paths. A fresh random
# password limits access to this process's local control endpoint. Keep the
# credential in the child environment and out of the logged command line.
def transfer(cmd, simulate=False):
    """Supervise a single rclone transfer through its private control endpoint."""
    password = secrets.token_hex(24)
    env = dict(os.environ,RCLONE_RC_USER='local',RCLONE_RC_PASS=password)
    auth = base64.b64encode(('local:'+password).encode()).decode()

    # Each POST calls one rclone core method. Bound network waits and close the
    # connection on every exit. A bad response must stop the transfer rather
    # than leave it running at an unconfirmed speed.
    def rpc(method, **params):
        """Send one authenticated loopback request with a bounded wait."""
        conn = http.client.HTTPConnection('127.0.0.1',15572,timeout=4)
        try:
            conn.request('POST','/core/'+method,json.dumps(params),
                         {'Authorization':'Basic '+auth,'Content-Type':'application/json'})
            resp = conn.getresponse()
            check(resp.status==200, f'RPC {method} {resp.status}')
            return json.loads(resp.read())
        finally:
            conn.close()

    # --- 3. Apply a safe initial ceiling before sending data ---
    # Take a real sample even during the live test. Use the same monotonic time
    # base here and in every update so the first tick cannot accidentally
    # satisfy the cooldown delay.
    control = Controller()
    temp,flags = sensors(False)
    rate,_ = control.update(temp,time.monotonic())
    proc = telemetry.spawn(cmd+['--rc','--rc-addr','127.0.0.1:15572','--bwlimit',f'{rate}M'],env=env)
    start = time.monotonic()
    previous = start
    count = 0
    tick = 0
    try:

        # --- 4. Observe and adjust the running transfer ---
        # Allow a short startup window for the listener to bind. If a tiny file
        # finishes before the listener responds, the process exit status still
        # decides success. A later connectivity loss is a fault.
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

            # The optional test substitutes a warm reading after the first tick.
            # In either mode read back the enforced byte rate, even on ticks
            # with no adjustment.
            new,reason = control.update(72 if simulate and tick else temp,now)
            if new!=rate:
                rpc('bwlimit',rate=f'{new}M')
                rate = new
            check(rpc('bwlimit')['bytesPerSecond']==rate*MIB,'bandwidth mismatch')

            # --- 5. Report measured throughput ---
            # The average covers the interval that just ended. The limit
            # describes the interval about to begin. Log every third ten-second
            # tick and whenever the rate changes. Anchor deadlines to the start
            # to avoid accumulating RPC latency.
            total = stats['bytes']
            thermal = {'heat':'REDUCE','cool':'INCREASE'}.get(reason,'COOLDOWN' if control.cool else 'HOLD')
            speed = (total-count)/MIB/(now-previous)
            # The first poll follows startup almost immediately. Wait for
            # a complete controller interval before displaying throughput.
            telemetry.update(limit=rate*MIB,thermal=thermal,
                             measured_bps=speed*MIB if tick else None,
                             window_seconds=now-previous if tick else None)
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
        check(telemetry.finish(proc)==0,'transfer failed')
        if simulate:
            check(tick>=3 and rate==2 and 1.6<speed<2.4,'live change not verified')
    finally:

        # --- 6. Clean up after controller failure ---
        # An exception can leave the child transferring. Request termination
        # first, then force it to exit after five seconds so the next job can
        # bind the port.
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
