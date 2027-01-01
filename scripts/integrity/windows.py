"""Strict Windows SSH protocol for the compiled and PowerShell entry points."""
import base64
from pathlib import Path
import re
import selectors
import subprocess
import time

from .batching import batches, RETRIES, TIMEOUT
from .models import Changed, Reference, Stamp, relative

WORKERS = Path(__file__).parent/'workers'
EXE = r'[A-Za-z]:\\(?:[A-Za-z0-9_-]+\\)*BackupHash\.exe'


def decode(value):
    """Decode three FILETIME values, size, volume serial and 64-bit file ID."""
    if not re.fullmatch('[0-9A-F]{88}',value):
        raise ValueError('Invalid metadata record')
    times = [(int(value[i:i+16],16)-116444736000000000)*100 for i in (0,16,32)]
    if any(not -(2**63)<=t<2**63 for t in times):
        raise ValueError('Timestamp exceeds catalog range')
    return Stamp(int(value[48:64],16),times[1],times[0],times[2],value[64:])


def exchange(command, payload, deadline, receive, cancel=None):
    """Stream bounded ASCII events without blocking on SSH startup or stderr.

    Keep stdin open until the remote process exits. EOF is its cancellation
    signal. The controller also enforces its own absolute wall-clock limit.
    """
    with subprocess.Popen(command,stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE,bufsize=0) as child:
        try:
            end = time.monotonic()+deadline
            pending, errors = b'', b''
            with selectors.DefaultSelector() as sel:
                for pipe in (child.stdout,child.stderr):
                    sel.register(pipe,selectors.EVENT_READ)
                sel.register(child.stdin,selectors.EVENT_WRITE)
                while sel.get_map():
                    left = end-time.monotonic()
                    if left<=0:
                        raise TimeoutError('SSH deadline')
                    if cancel is not None and cancel.is_set():
                        raise RuntimeError('Cancelled Windows query')
                    for key,_ in sel.select(min(left,.25) if cancel is not None else left):
                        pipe = key.fileobj
                        if pipe is child.stdin:
                            payload = payload[pipe.write(payload[:4096]):]
                            if not payload:
                                sel.unregister(pipe)
                            continue
                        chunk = pipe.read(4096)
                        if not chunk:
                            sel.unregister(pipe)
                        elif pipe is child.stderr:
                            errors = (errors+chunk)[-4096:]
                        else:
                            pending += chunk
                            while b'\n' in pending:
                                line,pending = pending.split(b'\n',1)
                                receive(line.rstrip(b'\r').decode('ascii'))
                            if len(pending)>512:
                                raise ValueError('Oversize reply')
            code = child.wait(timeout=max(0,end-time.monotonic()))
            if code==124 or (code==255 and re.search(
                    rb'connection (reset|closed|refused|timed out)|broken pipe|no route to host|network is unreachable',
                    errors,re.I)):
                raise TimeoutError('Windows worker deadline or transport interruption')
            if code or pending or payload:
                raise RuntimeError(f'Windows worker failed or incomplete (exit {code})')
        except BaseException:
            child.kill()
            raise


class Windows:
    """Use one explicit launcher per job. No fallback or path interpolation."""
    def __init__(self, remote, root, policy, progress=None):
        self.method = policy['source_hash_method']
        self.count = policy['hash_workers']
        if self.method not in ('windows','powershell') or type(self.count)!=int or not 1<=self.count<=4:
            raise ValueError('Invalid Windows worker policy')
        self.exe = policy.get('windows_helper','')
        if self.method=='windows' and not re.fullmatch(EXE,self.exe):
            raise ValueError('Expected simple absolute BackupHash.exe path')
        self.root = root.replace('\\','/').rstrip('/')
        if not re.fullmatch('[a-zA-Z]:/.+',self.root):
            raise ValueError('Expected Windows source root')
        relative(self.root[3:])
        self.progress = progress
        self.cancel = None
        self.ssh = ['ssh','-F','/dev/null','-T','-oBatchMode=yes','-oIdentitiesOnly=yes',
                    '-oStrictHostKeyChecking=yes','-oConnectTimeout=10','-oServerAliveInterval=15',
                    '-oServerAliveCountMax=3','-oUserKnownHostsFile="'+str(Path(remote['known_hosts']).expanduser())+'"',
                    '-i',str(Path(remote['key']).expanduser()),'-l',remote['user'],'--',remote['host']]

    def command(self, action):
        """Transmit the trusted C# source separately only for the PowerShell launcher."""
        if self.method=='windows':
            return self.ssh+[f'{self.exe} {action} {self.count}'],b''
        code = (WORKERS/'windows.ps1').read_text().replace('ACTION',action).replace('COUNT',str(self.count))
        encoded = base64.b64encode(code.encode('utf-16le')).decode()
        return (self.ssh+['powershell.exe -NoProfile -NonInteractive -EncodedCommand '+encoded],
                base64.b64encode((WORKERS/'BackupHash.cs').read_bytes())+b'\n')

    def query(self, sizes, hashing=False):
        """Return one Stamp, Reference or Changed per name after full validation."""
        action = 'hash' if hashing else 'metadata'
        cmd,header = self.command(action)
        result = {}
        for names,line in batches(self.root,sizes,hashing):
            for attempt in range(len(RETRIES)+1):
                records,progress = {},{}

                def receive(message):
                    """Parallel replies may arrive out of order. Never accept a duplicate."""
                    fields = message.split(' ')
                    if len(fields)<3 or not re.fullmatch('0|[1-9][0-9]*',fields[1]):
                        raise ValueError('Invalid worker record')
                    kind,index = fields[0],int(fields[1])
                    if index>=len(names) or names[index] in records:
                        raise ValueError('Unknown or duplicate index')
                    name = names[index]
                    if kind=='P' and hashing and len(fields)==3 and fields[2].isdigit():
                        count = int(fields[2])
                        if not progress.get(name,0)<count<=2**63-1:
                            raise ValueError('Invalid progress')
                        progress[name] = count
                        if self.progress:
                            self.progress(name,count)
                    elif kind=='E' and len(fields)==3 and fields[2] in ('changed','locked','missing'):
                        records[name] = Changed(fields[2])
                    elif kind=='M' and not hashing and len(fields)==3:
                        records[name] = decode(fields[2])
                    elif kind=='H' and hashing and len(fields)==5 and re.fullmatch('[0-9A-F]{64}',fields[4]):
                        before,after = map(decode,fields[2:4])
                        if before!=after or before.size!=sizes[name]:
                            records[name] = Changed('source changed')
                        elif progress.get(name,0)>before.size:
                            raise ValueError('Progress exceeds file length')
                        else:
                            records[name] = Reference(before,bytes.fromhex(fields[4]),'SOURCE_'+self.method.upper())
                    else:
                        raise ValueError('Invalid worker reply')

                try:
                    args = (cmd,header+line,TIMEOUT[action]+10,receive)
                    if self.cancel is None:
                        exchange(*args)
                    else:
                        exchange(*args,self.cancel)
                except (TimeoutError,subprocess.TimeoutExpired):
                    if attempt==len(RETRIES):
                        raise
                    if self.cancel is None:
                        time.sleep(RETRIES[attempt])
                    elif self.cancel.wait(RETRIES[attempt]):
                        raise RuntimeError('Cancelled Windows retry')
                    continue
                if len(records)!=len(names):
                    raise ValueError('Incomplete worker reply')
                result.update(records)
                break
        return result
