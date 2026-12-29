from adaptive import Controller, transfer
from backup import ROOT, drive
from tempfile import TemporaryDirectory
from pathlib import Path
import hashlib,sys

c = Controller()
assert c.update(55,0)[0]==5
assert c.update(62,59)[0]==5
assert c.update(62,60)[0]==6
assert c.update(58,61)[0]==6
assert c.update(59,120)[0]==6
assert c.update(58,121)[0]==6
assert c.update(58,181)[0]==8
for temp,rate in zip((60,64,67,69,71,73),(6,5,4,3,2,1)):
    assert c.update(temp,200)[0]==rate
try:
    c.update(75,201)
except SystemExit:
    pass
else:
    raise AssertionError('cutoff')
print('Simulations passed',flush=True)
if len(sys.argv)>1:
    drive()
    with TemporaryDirectory(dir=ROOT) as folder:
        dest = Path(folder)/'sample'
        transfer(['rclone','copyto','--config','/dev/null','--transfers','1','--checkers','2',
                  '--multi-thread-streams','0','--retries','1',sys.argv[1],dest],simulate=True)
        with dest.open('rb') as stream:
            assert hashlib.file_digest(stream,'sha256').hexdigest()==sys.argv[2].lower()
        print('Live change and checksum passed')
