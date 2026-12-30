"""Render bounded, terminal-safe screens. Coordinates never enter the collectors."""
import argparse
import curses
import json
import math
import sys
import time

from monitor import Monitor

PAGES = ('Overview','Storage','Datasets','Transfers','Events')
KEYS = ' 1 Overview  2 Storage  3 Datasets  4 Transfers  5 Events  R Refresh  Q Quit'
MODES = dict(copy='BASELINE COPY',sync='SYNC',verify='VERIFY',audit='SHA-256 AUDIT',initialize='INITIALIZING')


def clip(value,width):
    # Never let a filename inject terminal commands or wrap the bottom row.
    text = ''.join(c if ' ' <= c <= '~' else '?' for c in str(value))
    return text if len(text)<=width else text[:max(0,width-3)]+'...'[:width]


def size(n):
    if n is None:
        return '--'
    for suffix in 'BKMGTPE':
        if abs(n)<1024:
            return f'{n:.1f}{suffix}' if n<100 and suffix!='B' else f'{n:.0f}{suffix}'
        n /= 1024
    return '>EiB'


def date(n):
    return time.strftime('%Y-%m-%d %H:%M:%S',time.localtime(n)) if n else '--'


def duration(n):
    if n is None or n<0:
        return '--'
    h,r = divmod(int(n),3600)
    return f'{h//24}d {h%24:02}h' if h>=24 else f'{h:02}:{r//60:02}:{r%60:02}'


def bar(n,total=100,width=20):
    pct = min(100,max(0,int(100*n/total))) if total and n is not None else None
    fill = int((pct or 0)*width/100)
    return '['+'#'*fill+'-'*(width-fill)+'] '+(f'{pct:3}%' if pct is not None else ' -- ')


def section(text,width):
    return ('--- '+text+' ').ljust(width,'-')


def countdown(t,now):
    if t['state']!='active':
        return 'Disabled' if t['enabled']=='disabled' else t['state'].capitalize()
    return duration(max(0,t['next']-now)) if t['next'] else 'Active'


def schedule_name(expression):
    return {'*-*-* *:00,30:00':'Every 30 min','Sun *-*-* 02:00:00':'Sun 02:00',
            None:'Every sync'}.get(expression,expression)


def operation(s):
    a = s['live']
    retry = s.get('retry')
    if retry:
        left = duration(max(0,retry['deadline']-s['now']))
        return [f" RETRY WAIT   {retry['mode']}   Attempt {retry['attempt']}/3 in {left}",
                ' Connection interrupted. Completed files remain on disk.',
                ' Next attempt  '+date(retry['deadline']),
                ' Hardware monitoring remains active.','']
    if s.get('hold') and not a:
        return [' SYNC ON HOLD', ' '+s['hold'], ' Check journalctl -u backup.service',
                ' After resolving the fault, run stop-sync and then start-sync.','']
    if not a:
        last = max((p for p in s['pairs'] if p.get('last_time')),key=lambda p:p['last_time'],default={})
        recent = next((e for e in s['events'] if e['mode']=='sync' and e['result']=='OK'),{})
        return [' IDLE     '+('Timers armed' if any(t['state']=='active' for t in s['timers'].values()) else 'No active timer'),
                ' Last file      '+last.get('last_file','--'),
                ' Transferred    '+date(last.get('last_time'))+'    Size '+size(last.get('last_size')),
                ' Last sync      '+('   '.join(f'{recent.get(k,0)} {k}' for k in ('added','modified','moved','deleted')) if recent else '--'),
                ' Local reuse    '+size(recent.get('reused'))+'    |    See [5] for recent events']
    elapsed = duration(s['now']-a.get('start',s['now']))
    title = MODES.get(a['mode'],'WORKING')
    if a['mode']=='audit':
        return [f" {title:<20} {bar(a.get('compared'),a.get('common'))}    Elapsed {elapsed}",
                ' Phase       '+a.get('phase','--'),
                f" Compared    {a.get('compared',0)}/{a.get('common','--')}    Mismatches {a.get('mismatches',0)}",
                ' Current     '+a.get('checking','--'),' Destination '+a.get('root','--')]
    active = a.get('active',[])
    f = max(active,key=lambda x:x.get('size') or 0,default={})
    more = f' (+{len(active)-1})' if len(active)>1 else ''
    return [f" {title:<20} {bar(a.get('bytes'),a.get('totalBytes'))}    ETA  {duration(a.get('eta'))}",
            f" Transferred  {size(a.get('bytes'))}/{size(a.get('totalBytes'))}    Speed {size(a.get('speed'))}/s    Limit {size(a.get('limit'))}/s",
            f" Files        {a.get('transfers',0)}/{a.get('totalTransfers','--')}    Elapsed {elapsed}    Thermal {a.get('thermal','N/A')}",
            ' Current'+more+'     '+f.get('name',a.get('phase','--')),
            f" File         {bar(f.get('bytes'),f.get('size'))}    {size(f.get('bytes'))}/{size(f.get('size'))}"]


def overview(s,w,h):
    cpu = s['health']
    temp = cpu['temperature']
    temperature = f'{temp:.1f} C' if temp is not None else 'N/A'
    usb = 'OK' if all(d['state']=='OK' for d in s['devices']) else 'CHECK'
    sensor = f" Power {cpu['power']} USB {usb}"
    lines = [section('SERVER HEALTH',w),
             f" CPU   {bar(cpu['cpu'])}   {temperature}    Load {cpu['load'][0]:.2f}   Up {duration(cpu['uptime'])}",
             f" RAM   {bar(cpu['used'],cpu['ram'])}  {size(cpu['used'])}/{size(cpu['ram'])}"+sensor]
    extra = max(0,h-24)
    disk_count = min(len(s['devices']),2+extra//2)
    pair_count = min(len(s['pairs']),2+extra-max(0,disk_count-2))
    def heading(text,items,count,key):
        more = len(items)-count
        return section(text+(f'  +{more} on [{key}]' if more else ''),w)
    lines += [heading('STORAGE DEVICES',s['devices'],disk_count,2),
              ' Device  Model                Size  Free   Use% Temp  SMART  Mountpoint']
    for d in s['devices'][:disk_count]:
        pct = f"{d['percent']:.0f}%" if 'percent' in d else '--'
        model = d.get('model') or '--'
        temp = f"{d['temperature']}C" if d.get('temperature') is not None else '--'
        health = {True:'PASS',False:'FAIL',None:'N/A'}[d.get('smart')]
        if d.get('smart_state') in ('STALE','ERROR','SLEEP'):
            health = d['smart_state']
        if d.get('smart_state')=='PARTIAL' and health!='FAIL':
            health = 'WARN'
        lines.append(f" {d.get('name','--'):<7.7} {clip(model,19):19} {size(d.get('total')):>5} {size(d.get('free')):>5} {pct:>5} {temp:>4}  {health:5}  {d['mount']}")
    lines += ['']*(2-disk_count)
    lines += [heading('BACKUP DATASETS',s['pairs'],pair_count,3),
              ' Source                  Mirror    History      Files    Verified   Status']
    ordered = sorted(s['pairs'],key=lambda p:(not p['enabled'],p['root']!=s['live'].get('root')))
    for p in ordered[:pair_count]:
        files = f"{p['files']:,}" if 'files' in p else '--'
        verified = 'Yes' if p['verified'] else ('No' if p['enabled'] else '--')
        lines.append(f" {clip(p['source'],23):23} {size(p.get('size')):>6}     {size(p.get('history')):>6}  {files:>9}    {verified:9}  {p['state']}")
    lines += ['']*(2-pair_count)
    lines += [section('CURRENT OPERATION',w),*operation(s)]
    lines.append(section('LAST SUCCESSFUL OPERATIONS -------------- SCHEDULE -------- NEXT RUN',w))
    for mode,name in [('copy','Backup'),('sync','Sync'),('audit','SHA-256')]:
        stamps = [p['success'].get(mode) for p in s['pairs'] if p['enabled']]
        stamp = min(stamps) if stamps and all(stamps) else None
        timer = s['timers'].get(mode)
        plan = schedule_name(timer['configured']) if timer else 'Manual / initial'
        due = countdown(timer,s['now']) if timer else '--'
        lines.append(f" {name:<12} {date(stamp):31} {clip(plan,16):16}  {due}")
    return lines


def details(s,page,w):
    # Keep long paths and device identifiers available on narrow screens.
    rows = []
    def field(label,text):
        text = str(text)
        for i in range(0,len(text),w-17):
            rows.append(f" {label if i==0 else '':15} "+text[i:i+w-17])
    if page==2:
        for d in s['devices']:
            rows.append(section((d.get('model') or 'DISK')+'   '+d['state'],w))
            for key in ('name','mount','fs','bus','uuid','expected'):
                field(key,d.get(key) or '--')
            field('Size / used',size(d.get('total'))+' / '+size(d.get('used'))+'   Free '+size(d.get('free')))
            detail = d.get('smart_details',{})
            field('SMART poll',d.get('smart_state','N/A')+'  '+date(d.get('smart_checked')))
            field('USB / driver',(d.get('bridge') or '--')+' / '+(d.get('driver') or '--'))
            if detail:
                field('Last sample',date(detail.get('measured')))
                field('Last health',{True:'Passed',False:'FAILED',None:'N/A'}[detail.get('passed')])
                field('Last temp',str(detail['temperature'])+' C' if detail.get('temperature') is not None else 'N/A')
                if 'warning_c' in d:
                    field('Warn at',str(d['warning_c'])+' C')
                for key,count in detail.get('values',{}).items():
                    change = detail.get('increases',{}).get(key)
                    delta = f'  (+{change} since prior sample)' if change else ''
                    field('SMART metric',f"{key.replace('_',' ')}: {count}{delta}")
                if detail.get('flags'):
                    field('Status flags',hex(detail['flags']))
            field('Read / write',size(d.get('read'))+'/s / '+size(d.get('write'))+'/s')
        h = s['health']
        field('CPU MHz',h['mhz'] or 'N/A')
        field('RX / TX',size(h['rx'])+'/s / '+size(h['tx'])+'/s')
        field('Power flags',hex(h['flags']) if h['flags'] is not None else 'N/A')
    elif page==3:
        for p in s['pairs']:
            rows.append(section(p['state'],w))
            field('Source',p['source'])
            field('Destination',p['root'])
            field('Mirror',size(p.get('size'))+'   Files '+str(p.get('files','--'))+'   History '+size(p.get('history')))
            field('Measured',date(p.get('measured')))
            field('Verified',p['verified'] if p['enabled'] else 'Disabled')
            for mode in MODES:
                if mode!='initialize':
                    field(mode,date(p['success'].get(mode)))
            field('Latest',p.get('problem',p.get('latest',{}).get('reason','--')))
            for name in p.get('latest',{}).get('protected',[]):
                field('Protected',name)
    elif page==4:
        rows.extend(operation(s))
        field('Destination',s['live'].get('root','--'))
        field('Updated',date(s['live'].get('updated')))
        if 'totalBytes' in s['live'] and s['live']['totalBytes']:
            field('Remaining',size(max(0,s['live']['totalBytes']-(s['live'].get('bytes') or 0))))
        field('Errors',s['live'].get('errors','--'))
        for f in s['live'].get('active',[]):
            field('File',f.get('name','--'))
            field('Progress',bar(f.get('bytes'),f.get('size')))
        for name,t in s['timers'].items():
            rows.append(section(name.upper()+'   '+t['state']+' / '+t['enabled'],w))
            field('Configured',t['configured'] or 'Every sync')
            field('Installed',t['installed'] or '--')
            field('Next trigger',date(t['next']))
        for e in s['events']:
            if e.get('last_time'):
                field(date(e['last_time'])[11:],e['last_file'])
    else:
        for alert in s['alerts']:
            field('Attention',alert)
        for e in s['events']:
            rows.append(f" {date(e['end'])}  {e['mode']:<8} {e['result']:<12} {duration(e['end']-e['start'])}  {size(e.get('bytes'))}")
            field('Destination',e['root'])
            if e.get('reason'):
                field('Reason',e['reason'])
        if not s['events']:
            rows.append(' No recorded operations yet.')
    return rows


def render(s,page=1,scroll=0,width=80,height=24):
    w = width-1
    if w<79 or height<24:
        return [clip('Resize to 80x24 or press Q.',max(0,w))]
    title = ' BACKUP STATUS' + ('   /   '+PAGES[page-1].upper() if page!=1 else '')
    right = clip(s['host'],25)+'   '+date(s['now'])
    rows = [title.ljust(w-len(right))+right, ' ! '+s['alerts'][0] if s['alerts'] else '='*w]
    body = overview(s,w,height) if page==1 else details(s,page,w)
    start = min(scroll,max(0,len(body)-height+3))
    rows += body[start:start+height-3]
    rows += ['']*(height-1-len(rows))
    rows += [KEYS if page==1 else f' [1-5] Views   Up/Down Scroll   R Refresh   Q Quit     Lines {start+1}-{min(len(body),start+height-3)} of {len(body)}']
    return [clip(line,w) for line in rows]


def color(line):
    if any(key in line for key in ('FAILED','MISSING','ERROR','MISMATCH','OFFLINE','WRONG UUID','CRITICAL')):
        return 1
    if line.startswith(' ! ') or any(key in line for key in ('BLOCKED','PENDING','INCOMPLETE','REDUCE','COOLDOWN')):
        return 3
    if 'DISABLED' in line or 'Disabled' in line:
        return 5
    if 'HEALTHY' in line or ' OK ' in line:
        return 2
    if line.startswith('---') or any(x in line for x in ('COPYING','VERIFYING','SYNCING','AUDITING','[#')):
        return 4
    return 0


def interactive(screen,monitor,args):
    try:
        curses.curs_set(0)
    except curses.error:
        pass
    colors = not args.no_color and curses.has_colors()
    if colors:
        curses.start_color()
        for index,c in enumerate((1,2,3,6,7),1):
            curses.init_pair(index,c,curses.COLOR_BLACK)
    page,offset,force = 1,0,False
    while True:
        s = monitor.sample(force)
        force = False
        h,w = screen.getmaxyx()
        screen.erase()
        for i,line in enumerate(render(s,page,offset,w,h)):
            style = color(line)
            if page==1 and i==3 and s['health']['temperature'] is not None:
                temp = s['health']['temperature']
                style = 1 if temp>=75 else 3 if temp>=67 else 2
            level = 0
            if page==1 and 7<=i<7+min(len(s['devices']),2+max(0,h-24)//2):
                level = s['devices'][i-7].get('level',0)
                style = 1 if level==3 else 3 if level else style
                drive = s['devices'][i-7]
                if drive.get('smart') is False:
                    style = 1
                elif (drive.get('temperature') or 0)>=drive.get('warning_c',101) or drive.get('smart_state') in ('STALE','PARTIAL'):
                    style = 3
            attr = curses.color_pair(style) if colors else 0
            if style==5:
                attr |= curses.A_DIM
            if i==0 or line.startswith('---') or level>=2:
                attr |= curses.A_BOLD
            try:
                screen.addstr(i,0,line,attr)
            except curses.error:
                break
        screen.refresh()
        screen.timeout(int(1000*args.interval))
        key = screen.getch()
        if key in (ord('q'),ord('Q')):
            return
        if ord('1')<=key<=ord('5'):
            page,offset = key-48,0
        elif key in (ord('r'),ord('R')):
            force = True
        elif key in (curses.KEY_DOWN,curses.KEY_UP) and page!=1:
            end = max(0,len(details(s,page,max(79,w-1)))-h+3)
            offset = max(0,min(end,offset+(1 if key==curses.KEY_DOWN else -1)))


def main():
    parser = argparse.ArgumentParser(description='Read-only backup dashboard (80x24 or larger)')
    parser.add_argument('--interval',type=float,default=1,help='seconds between refreshes (default 1)')
    parser.add_argument('--no-color',action='store_true')
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--once',action='store_true',help='print one 80x24 snapshot')
    group.add_argument('--json',action='store_true',help='print one structured snapshot')
    args = parser.parse_args()
    if not math.isfinite(args.interval) or not .1<=args.interval<=86400:
        parser.error('interval must be between 0.1 and 86400 seconds')
    monitor = Monitor()
    time.sleep(.1)
    if args.json:
        print(json.dumps(monitor.sample(),indent=2))
    elif args.once or not (sys.stdin.isatty() and sys.stdout.isatty()):
        print('\n'.join(render(monitor.sample())))
    else:
        try:
            curses.wrapper(interactive,monitor,args)
        except KeyboardInterrupt:
            pass
