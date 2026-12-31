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
    """Sanitize terminal text and clip it to one cell."""
    # Never let a filename inject terminal commands or wrap the bottom row.
    text = ''.join(c if ' ' <= c <= '~' else '?' for c in str(value))
    return text if len(text)<=width else text[:max(0,width-3)]+'...'[:width]


def size(n):
    """Format a byte count in compact binary units."""
    if n is None:
        return '--'
    for suffix in 'BKMGTPE':
        if abs(n)<1024:
            return f'{n:.1f}{suffix}' if n<100 and suffix!='B' else f'{n:.0f}{suffix}'
        n /= 1024
    return '>EiB'


def date(n):
    """Render a local timestamp when available."""
    return time.strftime('%Y-%m-%d %H:%M:%S',time.localtime(n)) if n else '--'


def duration(n):
    """Format a nonnegative time interval for a fixed-width column."""
    if n is None or n<0:
        return '--'
    h,r = divmod(int(n),3600)
    return f'{h//24}d {h%24:02}h' if h>=24 else f'{h:02}:{r//60:02}:{r%60:02}'


def bar(n,total=100,width=20,*,precise=False):
    """Keep resource meters compact and show tenths for operation progress."""
    fill = 0
    label = '--'
    if n is not None and total and total>0:
        done = min(total,max(0,n))
        fill = int(done*width//total)
        if precise:
            # Round integer byte and file counts to the nearest tenth.
            # Reserve both endpoints for actual zero and completion, even
            # when only a single byte separates the counts.
            tenths = (2000*done+total)//(2*total)
            if done<total:
                tenths = min(tenths,999)
            label = '<0.1%' if done and not tenths else f'{tenths/10:.1f}%'
        else:
            label = f'{int(100*done/total)}%'
    return '['+'#'*fill+'-'*(width-fill)+'] '+label.rjust(6 if precise else 4)


def section(text,width):
    """Fill the available width with a labeled divider."""
    return ('--- '+text+' ').ljust(width,'-')


def countdown(t,now):
    """Describe a timer state or the wait until its next trigger."""
    if t['state']!='active':
        return 'Disabled' if t['enabled']=='disabled' else t['state'].capitalize()
    return duration(max(0,t['next']-now)) if t['next'] else 'Active'


def schedule_name(expression):
    """Abbreviate common schedules while preserving custom expressions."""
    return {'*-*-* *:00,30:00':'Every 30 min','Sun *-*-* 02:00:00':'Sun 02:00',
            None:'Every sync'}.get(expression,expression)


def rate(n):
    """Format a byte rate with explicit binary units."""
    # All transfer counters are bytes. Spell out binary units so a displayed
    # rate cannot be mistaken for megabits per second or decimal MB/s.
    if n is None:
        return '--'
    for unit in ('B/s','KiB/s','MiB/s','GiB/s','TiB/s','PiB/s'):
        if n < 1024 or unit=='PiB/s':
            return f'{n:.1f} {unit}'
        n /= 1024


def cells(values,widths,sep=' ',right=()):
    """Fit values independently so long fields never shift later columns."""
    # Bound each cell independently before combining the columns. No field
    # can shift its neighbours, even for a long device name or file count.
    fields = []
    for i,(value,width) in enumerate(zip(values,widths,strict=True)):
        text = clip(value,width)
        fields.append(text.rjust(width) if i in right else text.ljust(width))
    return sep.join(fields).rstrip()


def table(values,widths,right=()):
    """Indent a table row using the common left margin."""
    return ' '+cells(values,widths,right=right)


def columns(w,*widths):
    """Allocate unused terminal width to the flexible column."""
    # Allocate the remaining space to one flexible field. The leading
    # margin plus the single separators consume one cell per column.
    spare = w-len(widths)-sum(width for width in widths if width is not None)
    return tuple(spare if width is None else width for width in widths)


LABEL_WIDTH = 15


def field_rows(label,text,w):
    """Wrap long values under one aligned label."""
    # All key/value rows, including continuations, share the same value
    # origin on both the summary and the scrollable detail pages.
    span = w-LABEL_WIDTH-2
    text = str(text) or '--'
    return [table((label if not i else '',text[i:i+span]),(LABEL_WIDTH,span))
            for i in range(0,len(text),span)]


def comparison_progress(a, now):
    """Estimate remaining comparison time using only work since this restart."""
    # check --download accounts for both readers in the aggregate, but
    # each active file already reports one copy. Never halve per-file data.
    # A local SHA-256 pass has its own single-reader byte count.
    total = a.get('comparison_total')
    done = a.get('comparison_bytes')
    credit = a.get('resumed_bytes',0)
    if a['mode']=='verify' and (credit or a.get('bytes') is not None):
        done = credit + (a.get('bytes') or 0)//2
    eta = None
    if total and done is not None:
        done = min(total,max(0,done))
        # Use the pass average, including thermal rests. Wait for a useful
        # sample and avoid promising completion during final validation.
        age = now-a.get('comparison_started',now)
        if age>=10 and credit<done<total and not a.get('errors'):
            eta = age*(total-done)/(done-credit)
    return done,total,eta


def operation(s,w=79,expanded=False):
    """Fit the current phase in five overview rows or expand paths on page 4."""
    a = s['live']
    def field(label,value):
        """Fit a single labeled observation onto the overview."""
        return table((label,value),columns(w,LABEL_WIDTH,None))
    retry = s.get('retry')
    if retry:
        left = duration(max(0,retry['deadline']-s['now']))
        return [field('RETRY WAIT',f"{retry['mode']} | Attempt {retry['attempt']}/3 in {left}"),
                ' Connection interrupted. Completed files remain on disk.',
                field('Next attempt',date(retry['deadline'])),
                ' Hardware monitoring remains active.','']
    if s.get('hold') and not a:
        return [' SYNC ON HOLD', ' '+s['hold'], ' Check journalctl -u backup.service',
                ' After resolving the fault, run stop-sync and then start-sync.','']
    if not a:
        last = max((p for p in s['pairs'] if p.get('last_time')),key=lambda p:p['last_time'],default={})
        recent = next((e for e in s['events'] if e['mode']=='sync' and e['result']=='OK'),{})
        summary = ' | '.join(f'{recent.get(k,0)} {k}' for k in ('added','modified','moved','deleted'))
        return [field('IDLE','Timers armed' if any(t['state']=='active' for t in s['timers'].values()) else 'No active timer'),
                field('Last file',last.get('last_file','--')),
                field('Transferred',date(last.get('last_time'))+' | Size '+size(last.get('last_size'))),
                field('Last sync',summary if recent else '--'),
                field('Local reuse',size(recent.get('reused'))+' | See [5] for recent events')]

    # Fixed label slots and shared group boundaries keep both labels and
    # values aligned across refreshes. Wider terminals grow the first cell.
    gap = ' | '
    metric = (max(map(len,('Speed','Elapsed','Thermal','Limit'))),12)
    group = sum(metric)+1
    left = w-1-2*(group+len(gap))
    first = (LABEL_WIDTH,left-LABEL_WIDTH-1)
    wide = (LABEL_WIDTH,left+group+len(gap)-LABEL_WIDTH-1)
    def metrics(label,value,key,reading,key2,reading2):
        """Align three label and value groups across operation rows."""
        return ' '+gap.join((cells((label,value),first).ljust(left),
                             cells((key,reading),metric).ljust(group),
                             cells((key2,reading2),metric)))
    def progress(label,done,total,key,reading):
        """Pair a progress bar with a right-hand metric."""
        return ' '+cells((label,bar(done,total,precise=True)),wide).ljust(sum(wide)+1)+gap+cells((key,reading),metric)

    elapsed = duration(s['now']-a.get('start',s['now']))
    title = MODES.get(a['mode'],'WORKING')
    stage = a.get('stage')
    if stage:
        # Inventory ETA covers this phase alone. The first batch has no
        # throughput sample and Windows has not yet confirmed any filenames.
        done,total = stage['done'],stage['total']
        age = max(0,s['now']-stage['started'])
        eta = age*(total-done)/done if total and 0<done<total else None
        batch = f"{stage['batch']}/{stage['batches']}" if stage.get('batch') else '--'
        name = stage.get('name') or '--'
        label = 'Batch starts' if stage.get('batch') else 'Current file'
        span = w-LABEL_WIDTH-2
        short = '...'+name[-(span-3):] if len(name)>span else name
        lines = [progress(title,done,total,'ETA',duration(eta)),
                 field('Phase',stage['label']),
                 metrics('Files',f"{done}/{total or '--'}",'Elapsed',elapsed,'Attempt',stage.get('attempt','--')),
                 field('Batch',batch)]
        return lines+(field_rows(label,name,w) if expanded else [field(label,short)])
    active = sorted(a.get('active',[]),key=lambda x:x.get('size') or 0,reverse=True)
    if a['mode'] in ('audit','verify') or a.get('duty') is not None:
        files = a.get('checks' if a['mode']=='verify' else 'compared',0)
        if a.get('resumed_files'):
            files = (files or 0)+a['resumed_files']
            title = 'VERIFY RESUMED'
        duty = f"{a['duty']}%" if a.get('duty') is not None else '--'
        done,total,eta = comparison_progress(a,s['now'])
        # Count fallback covers zero-byte trees and older worker snapshots.
        amount,goal = (done,total) if total else (files,a.get('common'))
        lines = [progress(title,amount,goal,'ETA',duration(eta)),
                 metrics('Compared',size(done)+'/'+size(total),'Duty',duty,'Thermal',a.get('thermal','--')),
                 metrics('Files',f"{files}/{a.get('common','--')}",'Elapsed',elapsed,
                         'Diffs' if a['mode']=='audit' else 'Errors',
                         a.get('mismatches' if a['mode']=='audit' else 'errors',0))]
        if not active and a.get('checking'):
            active = [dict(name=a['checking'])]
        if not active:
            return lines+[field('Phase',a.get('phase','--')),field('Current file','--')]
    else:
        adaptive = a.get('limit') is not None
        speed = a.get('measured_bps') if adaptive else a.get('speed')
        lines = [progress(title,a.get('bytes'),a.get('totalBytes'),'ETA',duration(a.get('eta'))),
                 metrics('Transferred',f"{size(a.get('bytes'))}/{size(a.get('totalBytes'))}",
                         'Speed',rate(speed),'Limit',rate(a.get('limit'))),
                 metrics('Files',f"{a.get('transfers',0)}/{a.get('totalTransfers','--')}",
                         'Elapsed',elapsed,'Thermal',a.get('thermal','N/A'))]
    # The summary shows the largest transfer. Page 4 expands the same
    # rows in place, once for each file, with no second progress list.
    for f in (active if expanded else active[:1]) or [{}]:
        label = 'Current file'
        if not expanded and len(active)>1:
            label = f'Current (+{len(active)-1})'
        path = f.get('name') or a.get('phase','--')
        # Keep the filename visible when a deep directory would consume
        # the entire overview. Page 4 always wraps the original full path.
        span = w-LABEL_WIDTH-2
        short = '...'+path[-(span-3):] if len(path)>span else path
        lines.extend(field_rows(label,path,w) if expanded else [field(label,short)])
        amount = size(f.get('bytes'))+'/'+size(f.get('size'))
        lines.append(progress('File',f.get('bytes'),f.get('size'),'Size',amount))
    return lines


def overview(s,w,h):
    """Assemble the summary within the available terminal height."""
    cpu = s['health']
    temp = cpu['temperature']
    temperature = f'{temp:.1f} C' if temp is not None else 'N/A'
    usb = 'OK' if all(d['state']=='OK' for d in s['devices']) else 'CHECK'
    health_cols = columns(w,5,len(bar(0)),None,5,13,3,8)
    lines = [section('SERVER HEALTH',w),
             table(('CPU',bar(cpu['cpu']),temperature,'Load',f"{cpu['load'][0]:.2f}",'Up',duration(cpu['uptime'])),health_cols),
             table(('RAM',bar(cpu['used'],cpu['ram']),size(cpu['used'])+'/'+size(cpu['ram']),'Power',cpu['power'],'USB',usb),health_cols)]
    extra = max(0,h-24)
    disk_count = min(len(s['devices']),2+extra//2)
    pair_count = min(len(s['pairs']),2+extra-max(0,disk_count-2))
    def heading(text,items,count,key):
        """Indicate when more items can be found on the detail page."""
        more = len(items)-count
        return section(text+(f'  +{more} on [{key}]' if more else ''),w)
    disk_cols = columns(w,7,19,5,5,4,5,5,None)
    def storage(*values):
        """Use the same column boundaries for disk values and headings."""
        return table(values,disk_cols,right=(2,3,4,5))
    lines += [heading('STORAGE DEVICES',s['devices'],disk_count,2),
              storage('Device','Model','Size','Free','Use%','Temp','SMART','Mountpoint')]
    for d in s['devices'][:disk_count]:
        pct = f"{d['percent']:.0f}%" if 'percent' in d else '--'
        model = d.get('model') or '--'
        temp = f"{d['temperature']}C" if d.get('temperature') is not None else '--'
        health = {True:'PASS',False:'FAIL',None:'N/A'}[d.get('smart')]
        if d.get('smart_state') in ('STALE','ERROR','SLEEP'):
            health = d['smart_state']
        if d.get('smart_state')=='PARTIAL' and health!='FAIL':
            health = 'WARN'
        lines.append(storage(d.get('name','--'),model,size(d.get('total')),size(d.get('free')),
                             pct,temp,health,d['mount']))
    lines += ['']*(2-disk_count)
    pair_cols = columns(w,None,7,7,11,9,13)
    def dataset(*values):
        """Align each dataset row with its header."""
        return table(values,pair_cols,right=(1,2,3))
    lines += [heading('BACKUP DATASETS',s['pairs'],pair_count,3),
              dataset('Source','Mirror','History','Files','Verified','Status')]
    ordered = sorted(s['pairs'],key=lambda p:(not p['enabled'],p['root']!=s['live'].get('root')))
    for p in ordered[:pair_count]:
        files = f"{p['files']:,}" if 'files' in p else '--'
        verified = 'Yes' if p['verified'] else ('No' if p['enabled'] else '--')
        lines.append(dataset(p['source'],size(p.get('size')),size(p.get('history')),files,verified,p['state']))
    lines += ['']*(2-pair_count)
    lines += [section('CURRENT OPERATION',w),*operation(s,w)]
    schedule_cols = columns(w,LABEL_WIDTH,22,None,13)
    prefix = section('LAST SUCCESSFUL OPERATIONS',sum(schedule_cols[:2])+2)
    lines.append(' '.join((prefix,'SCHEDULE '.ljust(schedule_cols[2],'-'),
                           'NEXT RUN '.ljust(schedule_cols[3],'-'))))
    for mode,name in [('copy','Backup'),('sync','Sync'),('audit','SHA-256')]:
        stamps = [p['success'].get(mode) for p in s['pairs'] if p['enabled']]
        stamp = min(stamps) if stamps and all(stamps) else None
        timer = s['timers'].get(mode)
        plan = schedule_name(timer['configured']) if timer else 'Manual / initial'
        due = countdown(timer,s['now']) if timer else '--'
        lines.append(table((name,date(stamp),plan,due),schedule_cols))
    return lines


def details(s,page,w):
    """Collect scrollable rows for the requested detail page."""
    # Keep long paths and device identifiers available on narrow screens.
    rows = []
    def field(label,text):
        """Append wrapped text without losing the rest of the value."""
        rows.extend(field_rows(label,text,w))
    if page==2:
        for d in s['devices']:
            rows.append(section((d.get('model') or 'DISK')+'   '+d['state'],w))
            for key in ('name','mount','fs','bus','uuid','expected'):
                field(key,d.get(key) or '--')
            rows.append(table(('Size / used',size(d.get('total'))+' / '+size(d.get('used')),
                               'Free',size(d.get('free'))),columns(w,LABEL_WIDTH,17,7,None)))
            detail = d.get('smart_details',{})
            rows.append(table(('SMART poll',d.get('smart_state','N/A'),date(d.get('smart_checked'))),
                              columns(w,LABEL_WIDTH,9,None)))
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
            rows.append(table(('Read',rate(d.get('read')),'Write',rate(d.get('write'))),
                              columns(w,LABEL_WIDTH,17,7,None)))
        h = s['health']
        field('CPU MHz',h['mhz'] or 'N/A')
        rows.append(table(('RX',rate(h['rx']),'TX',rate(h['tx'])),columns(w,LABEL_WIDTH,17,7,None)))
        field('Power flags',hex(h['flags']) if h['flags'] is not None else 'N/A')
    elif page==3:
        for p in s['pairs']:
            rows.append(section(p['state'],w))
            field('Source',p['source'])
            field('Destination',p['root'])
            rows.append(table(('Mirror',size(p.get('size')),'Files',p.get('files','--'),'History',size(p.get('history'))),
                              columns(w,LABEL_WIDTH,12,7,14,8,None)))
            field('Measured',date(p.get('measured')))
            field('Verified',p['verified'] if p['enabled'] else 'Disabled')
            for mode in MODES:
                if mode!='initialize':
                    field(mode,date(p['success'].get(mode)))
            field('Latest',p.get('problem',p.get('latest',{}).get('reason','--')))
            for name in p.get('latest',{}).get('protected',[]):
                field('Protected',name)
    elif page==4:
        rows.extend(operation(s,w,expanded=True))
        live = s['live']
        comparing = live.get('mode') in ('audit','verify')
        window = live.get('window_seconds')
        if comparing:
            if live.get('resumed_files'):
                field('Reused',f"{live['resumed_files']:,} files | {size(live['resumed_bytes'])}")
            if not live.get('stage') and (live.get('active') or live.get('checking')):
                field('Phase',live.get('phase','--'))
            done,total,_ = comparison_progress(live,s['now'])
            field('Remaining',size(total-done) if total is not None and done is not None else '--')
        elif window:
            field('Speed window',f'{window:.1f} s average | Limit is the current cap')
        elif s['live'].get('speed') is not None and s['live'].get('limit') is None:
            field('Speed source','rclone estimate')
        field('Destination',s['live'].get('root','--'))
        field('Updated',date(s['live'].get('updated')))
        if not comparing and s['live'].get('totalBytes'):
            field('Remaining',size(max(0,s['live']['totalBytes']-(s['live'].get('bytes') or 0))))
        if live.get('mode')!='verify':
            field('Errors',s['live'].get('errors','--'))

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
            rows.append(table((date(e['end']),e['mode'],e['result'],duration(e['end']-e['start']),
                               size(e.get('bytes'))),(20,11,14,11,12)))
            field('Destination',e['root'])
            if e.get('reason'):
                field('Reason',e['reason'])
        if not s['events']:
            rows.append(' No recorded operations yet.')
    return rows


def render(s,page=1,scroll=0,width=80,height=24):
    """Build a bounded screen for the current page and scroll position."""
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
    """Select a terminal color for the meaning of a row."""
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
    """Refresh the display and handle scrolling, page selection and exit."""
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
    """Dispatch snapshot, JSON and interactive display modes."""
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
