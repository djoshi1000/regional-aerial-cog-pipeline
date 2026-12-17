"""Rolling batch controller and durable registry. No automatic local output deletion.
"""
from pathlib import Path
from datetime import datetime, timezone
from collections import Counter, defaultdict, deque
import csv, hashlib, json, math, os, shutil, subprocess, sys, time, uuid

# Defaults overridden by CLI configuration.
TILES_PER_BATCH = 100
WORKERS = 4
THREADS = 4
MAX_UNTRANSFERRED_BATCHES = 10000
MIN_FREE_GIB = 30
TEMP_GIB_PER_WORKER = 5
EST_COG_GIB_PER_TILE = 0.30
WAIT_SECONDS = 30
CACHE_GIB = 2
WARP_MEMORY_MB = 1024
QUALITY = 85
RESAMPLING = 'cubic'
BLOCK = 512
GIB = 1024**3
MIB = 1024**2
WAIT_FOR_SPACE = True

def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def now():
    return datetime.now(timezone.utc).isoformat()


def sig(p):
    s = Path(p).stat()
    return [s.st_size, s.st_mtime_ns]


def sha(p):
    h = hashlib.sha256()
    with Path(p).open('rb') as f:
        for data in iter(lambda: f.read(8*MIB), b''):
            h.update(data)
    return h.hexdigest()


def atomic_text(p, data):
    p = Path(p)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        with tmp.open('w', encoding='utf-8', newline='') as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        tmp.replace(p)
    finally:
        tmp.unlink(missing_ok=True)


def save(p, data):
    atomic_text(p, json.dumps(data, indent=2, ensure_ascii=False, default=str) + '\n')


def load(p):
    return json.loads(Path(p).read_text(encoding='utf-8'))


def write_csv(p, rows, fields):
    import io
    buf = io.StringIO(newline='')
    writer = csv.DictWriter(buf, fieldnames=fields, extrasaction='ignore')
    writer.writeheader()
    writer.writerows(rows)
    atomic_text(p, buf.getvalue())


def under(p, parent):
    return p == parent or parent in p.parents


def reference_info(gdal, osr, ref):
    old = gdal.GetConfigOption('GDAL_PAM_ENABLED')
    ds = vrt = None
    try:
        gdal.SetConfigOption('GDAL_PAM_ENABLED','NO')
        ds = gdal.Open(str(ref),gdal.GA_ReadOnly)
        require(ds is not None, 'Cannot open reference')
        crs = ds.GetSpatialRef()
        require(crs is not None and crs.IsProjected(), 'Reference CRS missing or geographic')
        gt = ds.GetGeoTransform()
        inches = [math.hypot(gt[1],gt[4])*crs.GetLinearUnits()/0.0254,
                  math.hypot(gt[2],gt[5])*crs.GetLinearUnits()/0.0254]
        require(all(math.isfinite(v) and v>0 for v in inches) and math.isclose(*inches,rel_tol=.01),'Non-square or invalid native resolution')
        web=osr.SpatialReference(); web.ImportFromEPSG(3857)
        vrt=gdal.AutoCreateWarpedVRT(ds,None,web.ExportToWkt(),gdal.GRA_Bilinear)
        pixel=abs(vrt.GetGeoTransform()[1])
        require(math.isfinite(pixel) and pixel>0,'Invalid projected resolution')
        return pixel, inches[0]
    finally:
        vrt=ds=None
        gdal.SetConfigOption('GDAL_PAM_ENABLED',old)


QA_FIELDS=['tile','batch','status','source_relative_path','file','size_mib','seconds','width','height','bands','epsg','pixel_m','compression','jpeg_quality','resampling','overviews','mask_flags','sampled_valid_fraction','source_unchanged','sha256','asset','metadata_asset','error']


def feature(record, prefix='', delivery=None):
    w,s,e,n=record['bbox_wgs84']
    props={k:record[k] for k in ('tile','file','epsg','pixel_m','bands','jpeg_quality','resampling','size_mib','sha256')}
    props.update(batch=record['batch'], asset=prefix+record['asset'], metadata=prefix+record['metadata_asset'])
    if delivery:
        props.update(transfer_status='TRANSFER_CONFIRMED', destination=delivery['destination'])
    else:
        props['transfer_status']='READY_FOR_TRANSFER'
    return {'type':'Feature','id':record['tile'],'geometry':{'type':'Polygon','coordinates':[[[w,s],[e,s],[e,n],[w,n],[w,s]]]},'properties':props}


def compact(r):
    return {k:v for k,v in r.items() if k!='source_metadata'}


class Controller:
    def __init__(self, control, stage, manifest, python, env, worker):
        self.control=control; self.stage=stage; self.manifest=manifest
        self.python=python; self.env=env; self.worker=worker
        self.batches=manifest['batches']; self.inputs={r['tile']:r for r in manifest['inventory']}
        self.state_dir=control/'Batch_Registry'; self.receipts=control/'Transfer_Receipts'; self.logs=control/'Logs'; self.work=stage/'_work'
        for p in (self.state_dir,self.receipts,self.logs,self.work): p.mkdir(parents=True,exist_ok=True)
        self.states={}
        for b in self.batches:
            p=self.state_dir/(b['id']+'.json')
            st=load(p) if p.exists() else {'id':b['id'],'state':'PENDING','records':{}}
            require(st['id']==b['id'] and set(st['records']).issubset(b['tiles']), 'Registry mismatch: '+b['id'])
            self.states[b['id']]=st
        self.active={}

    def persist(self, st):
        save(self.state_dir/(st['id']+'.json'),st)

    def folder(self, bid): return self.stage/bid

    def collect_receipts(self):
        changed=False
        for bid,st in self.states.items():
            if st['state']!='READY_FOR_TRANSFER': continue
            p=self.receipts/(bid+'.confirmed.txt')
            if not p.is_file(): continue
            raw=p.read_text(encoding='utf-8-sig')
            entries=dict(line.split('=',1) for line in raw.splitlines() if '=' in line)
            dest=entries.get('DESTINATION','').strip()
            if entries.get('QA','').strip()!='PASS' or entries.get('TRANSFER','').strip()!='VERIFIED' or not dest:
                print('Receipt not accepted (need QA=PASS, TRANSFER=VERIFIED, DESTINATION=...):',p,flush=True)
                continue
            if '?' in dest:  # prevent SAS token or query string being retained
                print('Use a destination without query string or SAS credentials:',p,flush=True); continue
            if p.stat().st_mtime < st['ready_epoch']-2:
                print('Receipt predates batch readiness:',p,flush=True); continue
            st['transfer']={'destination':dest,'confirmed_at':now(),'receipt_text':raw,'verification':'operator attestation; not independently verified by this program'}
            st['state']='TRANSFER_CONFIRMED'
            self.persist(st); changed=True
            print('TRANSFER CONFIRMED:',bid,'| local batch may be removed; registry retained',flush=True)
        if changed: self.export_registry()

    def export_registry(self):
        rows=[]; bs=[]; features=[]
        for b in self.batches:
            bid=b['id']; st=self.states[bid]; state=st['state']; tr=st.get('transfer',{})
            bs.append({'batch':bid,'tiles':len(b['tiles']),'converted':sum(r.get('status')=='PASS' for r in st['records'].values()),'state':state,'local_folder_exists':self.folder(bid).is_dir(),'local_folder':str(self.folder(bid)),'destination':tr.get('destination',''),'ready_at':st.get('ready_at',''),'confirmed_at':tr.get('confirmed_at',''),'storage_gib':st.get('storage_gib',''),'wall_minutes':st.get('wall_minutes','')})
            for tile in b['tiles']:
                r=st['records'].get(tile,{})
                row={**r,'tile':tile,'batch':bid,'source_relative_path':self.inputs[tile]['relative_path'],'conversion_status':r.get('status','PENDING'),'batch_state':state,'destination':tr.get('destination',''),'confirmed_at':tr.get('confirmed_at','')}
                if r.get('asset'): row['asset']=bid+'/'+r['asset']
                if r.get('metadata_asset'): row['metadata_asset']=bid+'/'+r['metadata_asset']
                rows.append(row)
                if state in ('READY_FOR_TRANSFER','TRANSFER_CONFIRMED') and r.get('status')=='PASS': features.append(feature(r,bid+'/',tr or None))
        write_csv(self.control/'Master_Tile_Registry.csv',rows,['tile','batch','conversion_status','batch_state','destination','confirmed_at']+[k for k in QA_FIELDS if k not in ('tile','batch','status')])
        write_csv(self.control/'Batch_Progress.csv',bs,list(bs[0]))
        save(self.control/'Master_Tile_Index.geojson',{'type':'FeatureCollection','features':features})
        save(self.control/'Collection_Metadata.json',{'title':self.manifest['title'],'settings':self.manifest['imagery'],'total_tiles':len(rows),'converted_tiles':sum(r['conversion_status']=='PASS' for r in rows),'cataloged_tiles':len(features),'transfer_confirmed_tiles':sum(r['batch_state']=='TRANSFER_CONFIRMED' for r in rows),'all_conversion_complete':len(features)==len(rows),'all_transfers_confirmed':all(r['batch_state']=='TRANSFER_CONFIRMED' for r in rows),'tile_index_geometry':'raster bounding rectangles, not valid-data footprints','asset_paths':'relative to local staging root; TIFF-only Azure uploads use flat names','updated_at':now()})

    def ready_count(self):
        return sum(s['state']=='READY_FOR_TRANSFER' for s in self.states.values())

    def free_gib(self): return shutil.disk_usage(self.stage).free/GIB

    def wait_capacity(self, bid, remaining):
        # Conservative reservation for a full batch; estimates, not a hard disk quota.
        target=MIN_FREE_GIB+TEMP_GIB_PER_WORKER*min(WORKERS,remaining)+EST_COG_GIB_PER_TILE*remaining
        require(target <= shutil.disk_usage(self.stage).total/GIB, 'Batch reservation exceeds entire staging drive capacity. Use smaller initial batches or adjust reserve settings.')
        while True:
            self.collect_receipts()
            ready=self.ready_count()
            free=self.free_gib()
            if ready<MAX_UNTRANSFERRED_BATCHES and free>=target: return
            if not WAIT_FOR_SPACE: raise RuntimeError(f"Insufficient capacity: free {free:.1f} GiB; need {target:.1f} GiB, ready batches {ready}. Resume later.")
            print(f'WAIT | {bid} | {ready} untransferred batch(es) | free {free:.1f} GiB | estimated need {target:.1f} GiB. Transfer a READY batch, record receipt, then free local space.',flush=True)
            time.sleep(WAIT_SECONDS)

    def job(self, bid, tile):
        entry=self.inputs[tile]; cfg=self.manifest['imagery']; folder=self.folder(bid)
        output=folder/'COGs'/f'{tile}_RGB_Native_3857_JPEG{QUALITY}.tif'
        meta=folder/'Metadata'/(tile+'.json')
        jobdir=self.work/(bid+'_'+tile+'_'+uuid.uuid4().hex[:10]); jobdir.mkdir()
        pid=hashlib.sha256(json.dumps({'source':entry,'imagery':cfg},sort_keys=True).encode()).hexdigest()
        j={'source':entry['path'],'source_relative_path':entry['relative_path'],'source_signature':entry['signature'],'sidecars':entry['sidecars'],'tile':tile,'title':self.manifest['title'],'output':str(output),'metadata':str(meta),'temp':str(jobdir),'processing_id':pid,'batch':bid,'pixel':cfg['pixel_m'],'native_inches':cfg['native_inches'],'quality':cfg['quality'],'resampling':cfg['resampling'],'threads':THREADS,'cache_gib':CACHE_GIB,'warp_mb':WARP_MEMORY_MB,'block':cfg['block'],'gdal':cfg['gdal'],'min_free_gib':MIN_FREE_GIB}
        jf=jobdir/'job.json'; save(jf,j)
        logdir=self.logs/bid; logdir.mkdir(exist_ok=True)
        log=logdir/(tile+'_'+uuid.uuid4().hex[:8]+'.log')
        with log.open('w',encoding='utf-8') as f:
            proc=subprocess.Popen([str(self.python),'-u',str(self.worker),str(jf)],env=self.env,stdout=f,stderr=subprocess.STDOUT)
        self.active[proc.pid]=(proc,tile,meta,jobdir,log,output,pid)
        print(f'START {bid} | {tile} | PID {proc.pid} | {len(self.active)} workers',flush=True)

    def process_batch(self,b):
        bid=b['id']; st=self.states[bid]; folder=self.folder(bid)
        # Pending/failed batches were never released. Check every existing output with worker on restart.
        existing=sum((folder/'COGs'/f'{tile}_RGB_Native_3857_JPEG{QUALITY}.tif').exists() for tile in b['tiles'])
        remaining=len(b['tiles'])-existing
        self.wait_capacity(bid,remaining)
        for p in (folder/'COGs',folder/'Metadata'): p.mkdir(parents=True,exist_ok=True)
        require(not (folder/'READY_FOR_TRANSFER.txt').exists(),'Unexpected ready marker for incomplete batch: '+bid)
        st['state']='PROCESSING'; self.persist(st); self.export_registry()
        queue=deque(b['tiles']); failures=0; completed=0; started=time.perf_counter(); last=started
        print(f'\n=== {bid} | {len(queue)} tiles | {WORKERS} workers x {THREADS} threads ===',flush=True)
        while queue or self.active:
            self.collect_receipts()
            while queue and not failures and len(self.active)<WORKERS:
                need=MIN_FREE_GIB+TEMP_GIB_PER_WORKER*(len(self.active)+1)
                if self.free_gib()<need:
                    if not self.active and not WAIT_FOR_SPACE: raise RuntimeError('Insufficient disk space; resume later.')
                    break
                tile=queue.popleft()
                self.job(bid,tile)
            for pid,item in list(self.active.items()):
                proc,tile,meta,jobdir,log,output,processing_id=item
                if proc.poll() is None: continue
                try:
                    require(proc.returncode==0,log.read_text(encoding='utf-8',errors='replace')[-2500:])
                    r=load(meta)
                    require(r.get('status')=='PASS' and r.get('tile')==tile and r.get('processing_id')==processing_id and output.is_file(), 'Worker output/record mismatch')
                    st['records'][tile]=compact(r)
                    # Only our finished worker's temporary directory is removed.
                    shutil.rmtree(jobdir)
                    completed+=1
                    print(f'PASS {bid} | {tile} | {r["size_mib"]:.2f} MiB | {r["seconds"]:.2f}s | {completed}/{len(b["tiles"])}',flush=True)
                except Exception as e:
                    st['records'][tile]={'tile':tile,'status':'FAIL','error':str(e),'log':str(log)}; failures+=1
                    print('FAIL',bid,tile,str(e),flush=True)
                self.persist(st)
                del self.active[pid]
            if failures and not self.active: break
            if time.perf_counter()-last>=WAIT_SECONDS:
                print(f'{bid} | {completed}/{len(b["tiles"])} checked | {len(self.active)} active | {len(queue)} queued | free {self.free_gib():.1f} GiB',flush=True); last=time.perf_counter()
            if queue or self.active: time.sleep(2)
        if failures:
            st['state']='FAILED'; self.persist(st); self.export_registry()
            raise RuntimeError('Batch failed; inspect logs. Rerun with same control folder to resume: '+bid)
        require(all(st['records'].get(t,{}).get('status')=='PASS' for t in b['tiles']), 'Incomplete batch: '+bid)
        st['wall_minutes']=round((time.perf_counter()-started)/60,2)
        self.package(b,st)

    def package(self,b,st):
        bid=b['id']; folder=self.folder(bid); rows=[st['records'][t] for t in b['tiles']]
        expected={r['file'] for r in rows}; actual={p.name for p in (folder/'COGs').glob('*.tif')}
        require(actual==expected, 'Unexpected or missing COGs in '+bid)
        for r in rows:
            require(sig(folder/r['asset'])==r['output_signature'], 'COG changed after QA: '+r['asset'])
        write_csv(folder/'QA_Report.csv',rows,QA_FIELDS)
        save(folder/'Batch_Tile_Index.geojson',{'type':'FeatureCollection','features':[feature(r) for r in rows]})
        save(folder/'Batch_Metadata.json',{'title':self.manifest['title'],'batch':bid,'tile_count':len(rows),'settings':self.manifest['imagery'],'qa':'automated structural and sampled checks passed; visual review required','tile_index_geometry':'raster bounding rectangles','assets':[{'tile':r['tile'],'asset':r['asset'],'metadata':r['metadata_asset'],'sha256':r['sha256']} for r in rows]})
        files=[]; known={r['asset']:r['sha256'] for r in rows}
        for p in sorted(folder.rglob('*')):
            if not p.is_file(): continue
            rel=p.relative_to(folder).as_posix()
            if rel in ('Batch_Manifest.json','READY_FOR_TRANSFER.txt'): continue
            require(not rel.endswith('.tmp'),'Unexpected temporary file in delivery: '+rel)
            files.append({'path':rel,'bytes':p.stat().st_size,'sha256':known.get(rel) or sha(p)})
        payload={'batch':bid,'files':files,'tile_count':len(rows),'verification':'compare transferred payload against these sizes and SHA-256 values; verify manifest separately'}
        save(folder/'Batch_Manifest.json',payload)
        st['manifest']=payload; st['manifest_sha256']=sha(folder/'Batch_Manifest.json')
        st['storage_gib']=round(sum(f['bytes'] for f in files)/GIB,3)
        st['ready_at']=now(); st['ready_epoch']=time.time(); st['state']='READY_FOR_TRANSFER'
        self.persist(st)  # durable before advertising availability
        self.ready_marker(st)
        self.export_registry()
        print(f'READY_FOR_TRANSFER | {bid} | {len(rows)} tiles | {st["storage_gib"]:.3f} GiB | {folder}',flush=True)

    def ready_marker(self,st):
        folder=self.folder(st['id'])
        if not folder.is_dir(): return
        if (folder/'READY_FOR_TRANSFER.txt').exists(): return
        manifest=folder/'Batch_Manifest.json'
        if not manifest.is_file() or sha(manifest)!=st['manifest_sha256']: return
        if not all((folder/f['path']).is_file() and (folder/f['path']).stat().st_size==f['bytes'] for f in st['manifest']['files']): return
        atomic_text(folder/'READY_FOR_TRANSFER.txt','Automated QA passed. Complete visual QA and verify transfer before removing this batch.\nKeep the batch folder name. Record confirmation in the separate control folder.\n')

    def run(self, max_batches=0):
        processed = 0
        self.collect_receipts()
        for b in self.batches:
            st=self.states[b['id']]
            if st['state']=='READY_FOR_TRANSFER':
                self.ready_marker(st)
                if not self.folder(b['id']).is_dir(): print('WARNING: Ready batch missing locally, no verified receipt. NOT regenerated:',b['id'],flush=True)
            if st['state'] in ('READY_FOR_TRANSFER','TRANSFER_CONFIRMED'):
                print('SKIP',b['id'],st['state'],flush=True); continue
            if max_batches and processed >= max_batches: break
            self.process_batch(b)
            processed += 1
        self.collect_receipts(); self.export_registry()
        remaining = sum(s['state'] not in ('READY_FOR_TRANSFER','TRANSFER_CONFIRMED') for s in self.states.values())
        print(f"Conversion session finished. Unfinished batches: {remaining}; pending full-package receipts: {self.ready_count()}", flush=True)
        print("Registry:", self.control/'Master_Tile_Registry.csv', flush=True)

    def stop_workers(self):
        for proc,*_ in self.active.values():
            if proc.poll() is None: proc.terminate()
        for proc,*_ in self.active.values():
            try: proc.wait(timeout=15)
            except subprocess.TimeoutExpired: proc.kill(); proc.wait()
        self.active.clear()


def verify_local_copy(control_directory, batch_id, destination_folder):
    """Verify every payload file and its manifest in a local/network copy.
    Does NOT mark visual QA passed or delete any file. Returns True on byte-for-byte match.
    """
    control=Path(control_directory)
    require(batch_id.startswith('Batch_') and batch_id[6:].isdigit(), 'Invalid batch ID')
    st=load(control/'Batch_Registry'/(batch_id+'.json'))
    require(st['state'] in ('READY_FOR_TRANSFER','TRANSFER_CONFIRMED'), 'Batch is not ready')
    dst=Path(destination_folder)
    require(sha(dst/'Batch_Manifest.json')==st['manifest_sha256'], 'Copied manifest mismatch')
    for f in st['manifest']['files']:
        p=dst/f['path']
        require(p.is_file() and p.stat().st_size==f['bytes'] and sha(p)==f['sha256'], 'Missing or changed copied file: '+str(p))
    print('All payload checksums verified:',batch_id, dst, flush=True)
    return True


