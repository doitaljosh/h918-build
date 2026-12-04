#!/usr/bin/env python3
"""H918 host maintenance. Run on Fedora, not the phone. No device writes."""
import argparse, hashlib, json, os, pathlib, re, shutil, subprocess, tarfile, time
P=pathlib.Path
ROOT=P(os.environ.get('H918_ROOT',str(P.home()/'h918-mainline'))).resolve()
SRC=ROOT/'linux-h918'; BUILD=ROOT/'build-h918-native'; REL='7.4.0-rc3-h918-stable01a+'
SAVE=ROOT/'releases'/'stable01a-55'; Q=ROOT/'.cleanup-quarantine'
OLD={'build-h918','build-h918-diag','build-h918-usb','build-h918-ufs','build-h918-hw','build-h918-splash','previous-candidates','phone-backups/boot-history'}
def fail(s): raise SystemExit(s)
def run(cmd,**kw): return subprocess.run(cmd,check=True,**kw)
def output(cmd): return subprocess.check_output(cmd,text=True).strip()
def digest(p):
    h=hashlib.sha256()
    with p.open('rb') as f:
        for b in iter(lambda:f.read(1024*1024),b''): h.update(b)
    return h.hexdigest()
def du(p):
    r=subprocess.run(['du','-sh','--',str(p)],text=True,stdout=subprocess.PIPE)
    if r.returncode not in (0,1): fail('du failed: '+str(p))
    return (r.stdout.split() or ['unknown'])[0]
def report_du(p):
    r=subprocess.run(['du','-h','-d','1',str(p)])
    if r.returncode==1: print('Warning: disk usage may be incomplete due to unreadable files.')
    elif r.returncode: r.check_returncode()
def verify_root():
    if not (SRC/'Makefile').is_file() or not (BUILD/'.config').is_file() or not (ROOT/'h918-boot-deploy.sh').is_file(): fail('Not the expected H918 host project or required files missing: '+str(ROOT))
def allowed(s):
    p=P(s)
    if p.is_absolute() or '..' in p.parts or str(p)!=s: fail('Use exact relative path: '+s)
    if not (s in OLD or re.fullmatch(r'modules-(?:notrace|stable01a(?:\.[A-Za-z0-9_-]+)?)',s)):
        fail('Not in the conservative cleanup allowlist: '+s)
    return p
def candidates():
    for s in sorted(OLD | {p.name for p in ROOT.glob('modules-*') if re.fullmatch(r'modules-(?:notrace|stable01a(?:\.[A-Za-z0-9_-]+)?)',p.name)}):
        p=ROOT/s
        if p.is_dir() and not p.is_symlink(): print(f'{du(p):>9}  {s}')
def inventory():
    print('Project:',ROOT); print('\nTop-level disk usage:')
    report_du(ROOT)
    print('\nConservative cleanup candidates (not automatically deleted):'); candidates()
    for n in ('backups','phone-backups','h918-stage5-native','h918-stage6-pmos','h918-stage9-graphics'):
        if (ROOT/n).is_dir():
            print('\nDetails:',n); report_du(ROOT/n)
    print('\nStage directories, backup roots, firmware and factory dumps remain protected.')
    print('\nDeploy script dependency hints:')
    for i,l in enumerate((ROOT/'h918-boot-deploy.sh').read_text(errors='replace').splitlines(),1):
        if re.search(r'\b(source|python[23]?|mkbootimg|cpio|initramfs|ramdisk|backup|stage[0-9]|build-h918)\b',l,re.I): print(f'{i}: {l}')
def snapshot(phone_hash):
    if SAVE.exists(): fail('Release already exists; use verify, do not overwrite it.')
    image=ROOT/'h918-boot-native-OFFLINE.img'; config=BUILD/'.config'; kernel=BUILD/'arch/arm64/boot/Image'; dtb=BUILD/'arch/arm64/boot/dts/qcom/msm8996-lg-h918.dtb'; modules=ROOT/'h918-stable01a-modules.tar.gz'; release=ROOT/'h918-stable01a-kernelrelease.txt'
    audit=ROOT/'h918-boot-native-audit.json'; deploy=ROOT/'h918-boot-deploy.sh'
    for p in [image,config,kernel,dtb,modules,release,audit,deploy,BUILD/'include/config/kernel.release']:
        if not p.is_file(): fail('Missing snapshot input: '+str(p))
    if image.stat().st_size!=40*1024*1024 or digest(image)!=phone_hash.lower(): fail('Local boot image does not match the 40 MiB phone boot partition hash.')
    if release.read_text().strip()!=REL or (BUILD/'include/config/kernel.release').read_text().strip()!=REL: fail('Kernel release mismatch.')
    if ('Linux version '+REL).encode() not in kernel.read_bytes(): fail('Image does not contain expected release string.')
    with tarfile.open(modules,'r:gz') as t:
        names=[x.name.removeprefix('./') for x in t.getmembers() if x.isfile()]
        if not all(n.startswith(REL+'/') for n in names) or REL+'/modules.dep' not in names or not any(n.endswith('.ko') for n in names): fail('Module archive layout is not the expected release.')
    tmp=SAVE.with_name(SAVE.name+'.incomplete'); tmp.mkdir(parents=True,exist_ok=False)
    for p,name in [(image,'boot.img'),(config,'kernel.config'),(kernel,'Image'),(dtb,'msm8996-lg-h918.dtb'),(modules,'modules.tar.gz'),(release,'kernelrelease.txt'),(audit,'boot-audit.json'),(deploy,'h918-boot-deploy.sh')]: shutil.copy2(p,tmp/name)
    if (BUILD/'Module.symvers').is_file(): shutil.copy2(BUILD/'Module.symvers',tmp/'Module.symvers')
    with (tmp/'source.patch').open('wb') as f: run(['git','-C',str(SRC),'diff','--binary','HEAD'],stdout=f)
    (tmp/'git-head.txt').write_text(output(['git','-C',str(SRC),'rev-parse','HEAD'])+'\n')
    # Keep the existing Git object database in place; a full kernel bundle can consume gigabytes.
    # Preserve all nonignored untracked files, including custom drivers. Ignored files are not copied.
    raw=subprocess.check_output(['git','-C',str(SRC),'ls-files','--others','--exclude-standard','-z'])
    with tarfile.open(tmp/'untracked-source.tar.gz','w:gz') as t:
        for n in raw.split(b'\0'):
            if n: t.add(SRC/os.fsdecode(n),arcname=os.fsdecode(n),recursive=False)
    (tmp/'toolchain.txt').write_text(output(['clang','--version'])+'\n'+output(['ld.lld','--version'])+'\n')
    (tmp/'phone-boot-sha256.txt').write_text(phone_hash.lower()+'\n')
    (tmp/'SHA256SUMS').write_text(''.join(f'{digest(p)}  {p.name}\n' for p in sorted(tmp.iterdir()) if p.is_file()))
    tmp.rename(SAVE); verify(); print('Saved',SAVE)
def verify():
    if not (SAVE/'SHA256SUMS').is_file(): fail('Verified release snapshot required first.')
    run(['sha256sum','--check','SHA256SUMS'],cwd=SAVE)
    if digest(SAVE/'boot.img')!=(SAVE/'phone-boot-sha256.txt').read_text().strip(): fail('Release phone hash mismatch')
def safe_dir(p):
    if not p.is_dir() or p.is_symlink() or p.resolve()!=p: fail('Not a regular directory or symlink in path: '+str(p))
    for x in output(['findmnt','-rn','-o','TARGET']).splitlines():
        if x==str(p) or x.startswith(str(p)+'/'): fail('Mounted directory inside candidate: '+x)
    if any(x.name=='.git' for x in p.rglob('.git')): fail('Candidate contains a Git repository/worktree: '+str(p))
def manifest():
    if not (Q/'manifest.json').is_file(): fail('No quarantine manifest.')
    return json.loads((Q/'manifest.json').read_text())
def quarantine(paths):
    verify()
    if Q.exists(): fail('Existing quarantine; restore or purge it first.')
    paths=[str(allowed(s)) for s in paths]
    if len(set(paths))!=len(paths): fail('Duplicate paths')
    for s in paths: safe_dir(ROOT/s)
    # Save historical build configs and boot audit metadata before moving output.
    history=ROOT/'releases'/'historical-metadata'; history.mkdir(parents=True,exist_ok=True)
    archive=history/('cleanup-'+time.strftime('%Y%m%d-%H%M%S')+'.tar.gz')
    with tarfile.open(archive,'x:gz') as t:
        for s in paths:
            p=ROOT/s
            if s.startswith('build-h918'):
                items=[p/n for n in ('.config','.config.old','Module.symvers','include/config/kernel.release')]
            elif s in ('previous-candidates','phone-backups/boot-history'):
                items=[x for x in p.rglob('*') if x.is_file() and not x.is_symlink() and (x.suffix in ('.json','.txt','.patch','.diff','.config','.sha256','.log') or x.name in ('SHA256SUMS','.config'))]
            else: items=[]
            for x in items:
                if x.is_file() and not x.is_symlink(): t.add(x,arcname=str(x.relative_to(ROOT)),recursive=False)
    with tarfile.open(archive,'r:gz') as t:
        for m in t:
            if m.isfile():
                f=t.extractfile(m)
                while f.read(1024*1024): pass
    print('Preserved historical metadata:',archive)
    Q.mkdir(); (Q/'manifest.json').write_text(json.dumps(paths))
    for s in paths:
        dest=Q/s; dest.parent.mkdir(parents=True,exist_ok=True); (ROOT/s).rename(dest); print('Quarantined',s)
    print('No space reclaimed yet. Run package/preflight or restore before purge.')
INITRAMFS_NAME='h918-hw-initramfs.cpio.gz'
INITRAMFS=ROOT/'initramfs'/INITRAMFS_NAME
COMPAT=ROOT/'build-h918-hw'/INITRAMFS_NAME

def preserve_initramfs():
    """Retain the packager's legacy input, not its whole build tree."""
    verify()
    old=Q/'build-h918-hw'/INITRAMFS_NAME
    if 'build-h918-hw' not in manifest() or not old.is_file() or old.is_symlink():
        fail('Expected regular initramfs archive not found in quarantine: '+str(old))
    if INITRAMFS.parent.is_symlink() or INITRAMFS.parent.resolve()!=INITRAMFS.parent:
        fail('Unsafe initramfs destination')
    INITRAMFS.parent.mkdir(exist_ok=True)
    if INITRAMFS.exists() or INITRAMFS.is_symlink():
        if INITRAMFS.is_symlink() or not INITRAMFS.is_file() or digest(INITRAMFS)!=digest(old):
            fail('Existing canonical initramfs differs; not overwriting.')
    else:
        with INITRAMFS.open('xb') as dst, old.open('rb') as src:
            shutil.copyfileobj(src,dst)
        shutil.copystat(old,INITRAMFS)
    run(['gzip','-t',str(INITRAMFS)])
    if digest(INITRAMFS)!=digest(old): fail('Initramfs copy differs')
    if COMPAT.parent.is_symlink() or COMPAT.parent.resolve()!=COMPAT.parent:
        fail('Unsafe legacy path')
    COMPAT.parent.mkdir(exist_ok=True)
    if COMPAT.is_symlink():
        if COMPAT.resolve()!=INITRAMFS: fail('Unexpected legacy symlink')
    elif COMPAT.exists(): fail('Legacy input already exists; not overwriting')
    else: COMPAT.symlink_to(P('..')/'initramfs'/INITRAMFS_NAME)
    print('Preserved:',INITRAMFS,du(INITRAMFS))
    print('SHA256:',digest(INITRAMFS))
    print('Compatibility symlink:',COMPAT)

def offline_validate(phone_hash):
    """Require byte-identical output to an independently checked phone image."""
    verify()
    expected=digest(SAVE/'boot.img')
    if not phone_hash or not re.fullmatch(r'[a-fA-F0-9]{64}',phone_hash) or phone_hash.lower()!=expected:
        fail('Supply the SHA256 measured independently on the confirmed phone boot partition; it must match the release.')
    candidate=ROOT/'h918-boot-native-OFFLINE.img'
    before=candidate.stat() if candidate.is_file() else None
    deploy('--package')
    if not candidate.is_file() or candidate.stat().st_size!=40*1024*1024:
        fail('Packaged candidate missing or wrong size.')
    after=candidate.stat()
    if before and (before.st_ino,before.st_mtime_ns,before.st_ctime_ns)==(after.st_ino,after.st_mtime_ns,after.st_ctime_ns):
        fail('Package command did not visibly regenerate candidate; refusing offline purge.')
    actual=digest(candidate)
    print('Saved boot image:',expected)
    print('Rebuilt package: ',actual)
    if actual!=expected:
        fail('Offline check requires byte-identical image; package differs. Quarantine retained. Inspect packaging/audit before deletion.')
    verify()
    print('PASS: package is byte-identical to the independently verified release. No ADB or flash performed.')

def restore():
    for s in manifest():
        allowed(s); p=Q/s
        if p.exists():
            if (ROOT/s).exists():
                if s=='build-h918-hw' and not COMPAT.parent.is_symlink() and COMPAT.is_symlink() and COMPAT.resolve()==INITRAMFS and set(COMPAT.parent.iterdir())=={COMPAT}:
                    COMPAT.unlink(); COMPAT.parent.rmdir()
                else: fail('Restore destination already exists: '+s)
            p.rename(ROOT/s); print('Restored',s)
    # Only remove manifest and now-empty quarantine directories.
    (Q/'manifest.json').unlink()
    for p in sorted(Q.rglob('*'),key=lambda x:len(x.parts),reverse=True):
        if p.is_dir(): p.rmdir()
    Q.rmdir()
def deploy(mode):
    env=dict(os.environ,H918_RPROC04_LAYOUT='1'); run(['bash',str(ROOT/'h918-boot-deploy.sh'),mode],cwd=ROOT,env=env)
def purge(confirm,sudo_delete=False,offline=False,phone_hash=None):
    if confirm!='STABLE01A': fail('Use --confirm STABLE01A after reviewing quarantine.')
    verify(); paths=manifest()
    if Q.is_symlink() or Q.resolve()!=Q: fail('Unexpected quarantine path.')
    for s in paths: allowed(s); safe_dir(Q/s)
    if sudo_delete:
        # Privileged operations are limited to the reviewed quarantine paths.
        for s in paths:
            found=output(['sudo','find',str(Q/s),'-xdev','-name','.git','-print','-quit'])
            if found: fail('Candidate contains a Git repository/worktree: '+found)
    # Package and preflight with quarantined paths absent. No flash.
    if offline: offline_validate(phone_hash)
    else: deploy('--package'); deploy('--preflight')
    # Verify the saved recovery image remains intact even if packaging regenerated the candidate.
    verify()
    for s in paths:
        p=Q/s
        safe_dir(p)
        if sudo_delete:
            run(['sudo','rm','-rf','--one-file-system','--',str(p)])
        else:
            shutil.rmtree(p)
        if p.exists(): fail('Deletion incomplete: '+str(p))
        print('Deleted',s)
    (Q/'manifest.json').unlink()
    for p in sorted(Q.rglob('*'),key=lambda x:len(x.parts),reverse=True):
        if p.is_dir(): p.rmdir()
    Q.rmdir(); run(['df','-h',str(ROOT)])
def build():
    if Q.exists(): fail('Finish cleanup or restore quarantine before building.')
    run(['make','-C',str(SRC),'O='+str(BUILD),'ARCH=arm64','LLVM=1','-j'+str(os.cpu_count() or 2),'Image','dtbs','modules'])
def main():
    a=argparse.ArgumentParser(description=__doc__); sub=a.add_subparsers(dest='mode',required=True)
    for n in ('inventory','verify','restore','build','package','preflight','preserve-initramfs'): sub.add_parser(n)
    sub.add_parser('offline-check').add_argument('--phone-hash',required=True)
    sub.add_parser('snapshot').add_argument('--phone-hash',required=True)
    sub.add_parser('quarantine').add_argument('paths',nargs='+')
    purge_parser=sub.add_parser('purge'); purge_parser.add_argument('--confirm',required=True); purge_parser.add_argument('--sudo-delete',action='store_true',help='Use sudo only for deleting reviewed quarantined directories')
    purge_parser.add_argument('--offline',action='store_true',help='Require freshly packaged boot image to be byte-identical to verified running release instead of ADB preflight')
    purge_parser.add_argument('--phone-hash',help='Independently measured phone boot partition SHA256 for offline mode')
    args=a.parse_args(); verify_root()
    if args.mode=='snapshot': snapshot(args.phone_hash)
    elif args.mode=='quarantine': quarantine(args.paths)
    elif args.mode=='purge': purge(args.confirm,args.sudo_delete,args.offline,args.phone_hash)
    elif args.mode=='preserve-initramfs': preserve_initramfs()
    elif args.mode=='offline-check': offline_validate(args.phone_hash)
    elif args.mode in ('package','preflight'): deploy('--'+args.mode)
    else: globals()[args.mode]()
if __name__=='__main__':
    if os.geteuid()==0: fail('Run as your normal Fedora user, not root.')
    main()
