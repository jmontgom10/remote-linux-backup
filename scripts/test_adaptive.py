from adaptive import Controller, transfer
from backup import ROOT, drive
from tempfile import TemporaryDirectory
from pathlib import Path
import hashlib,sys

# --- 1. Advance a simulated clock ---
# The starting sample begins a cooldown. Compare the readings at 59 and 60
# seconds, then interrupt a second cooldown with a warmer sample. The previous
# waiting time must not carry over.
c = Controller()
assert c.update(55,0)[0]==5
assert c.update(62,59)[0]==5
assert c.update(62,60)[0]==6
assert c.update(58,61)[0]==6
assert c.update(59,120)[0]==6
assert c.update(58,121)[0]==6
assert c.update(58,181)[0]==8

# --- 2. Exercise every rising boundary ---
# A sample exactly on a threshold must choose the slower speed immediately. At
# 75 C the only acceptable result is termination, even at the minimum rate.
for temp,rate in zip((60,64,67,69,71,73),(6,5,4,3,2,1)):
    assert c.update(temp,200)[0]==rate
try:
    c.update(75,201)
except SystemExit:
    pass
else:
    raise AssertionError('cutoff')
print('Simulations passed',flush=True)

# --- 3. Optional live transfer ---
# With no arguments the tests above use no transfer. Supplying an rclone source
# and an expected SHA-256 digest enables a real temporary copy. Use Pi mode and
# a sufficiently large disposable file so the speed change can be measured
# before the child exits.
if len(sys.argv)>1:
    drive()
    with TemporaryDirectory(dir=ROOT) as folder:
        dest = Path(folder)/'sample'
        transfer(['rclone','copyto','--config','/dev/null','--transfers','1','--checkers','2',
                  '--multi-thread-streams','0','--retries','1',sys.argv[1],dest],simulate=True)
        with dest.open('rb') as stream:
            assert hashlib.file_digest(stream,'sha256').hexdigest()==sys.argv[2].lower()
        print('Live change and checksum passed')
