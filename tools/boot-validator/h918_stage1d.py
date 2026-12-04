#!/usr/bin/env python3
"""Offline H918 boot candidate preflight and optional legacy boot.img repack.

No adb/fastboot, device writes, kernel-tree edits, or network requests.
Outputs are UNTESTED development artifacts; never flash without recovery proof.
"""
import argparse
import gzip
import hashlib
import json
from pathlib import Path
import struct
import sys
import zlib

PAGE = 4096
PARTITION = 40 * 1024 * 1024
STOCK_KERNEL_ADDR = 0x80008000
STOCK_RAMDISK_ADDR = 0x82200000
STOCK_ID = {
    'qcom,msm-id': bytes.fromhex('000000f600030001'),
    'qcom,pmic-id': bytes.fromhex('00020009000100130000000000000000'),
    'qcom,board-id': bytes.fromhex('00000c0800000000'),
}
RAM_BANKS = [(0x80000000, 0x80000000), (0x100000000, 0x7e4c0000)]
RESERVED_REGIONS = (
{'framebuffer@84201000': (2216693760, 23064576), 'memory@85800000': (2239758336, 6291456), 'memory@85e00000': (2246049792, 2097152), 'smem-mem@86000000': (2248146944, 2097152), 'memory@86200000': (2250244096, 31457280), 'mpss@88000000': (2281701376, 110100480), 'adsp@8e900000': (2391801856, 29360128), 'slpi@90500000': (2421161984, 10485760), 'gpu@90f00000': (2431647744, 1048576), 'venus@91000000': (2432696320, 5242880), 'mba@91500000': (2437939200, 2097152), 'framebuffer@b1c00000': (2982150144, 37744640), 'memory@c0000000': (3221225472, 1048576), 'framebuffer@c0100000': (3222274048, 12582912)}
 if __import__('os').environ.get('H918_RPROC04_LAYOUT') == '1'
 else (
{
    'framebuffer@84201000': (0x84201000, 0x15ff000),
    'memory@85800000': (0x85800000, 0x600000),
    'memory@85e00000': (0x85e00000, 0x200000),
    'smem-mem@86000000': (0x86000000, 0x200000),
    'memory@86200000': (0x86200000, 0x1e00000),
    'mpss@88000000': (0x88000000, 0x6900000),
    'adsp@8e900000': (0x8e900000, 0x1b00000),
    'slpi@90400000': (0x90400000, 0xa00000),
    'gpu@90e00000': (0x90e00000, 0x100000),
    'venus@90f00000': (0x90f00000, 0x500000),
    'mba@91400000': (0x91400000, 0x200000),
    'framebuffer@b1c00000': (0xb1c00000, 0x23ff000),
    'memory@c0000000': (0xc0000000, 0x100000),
    'framebuffer@c0100000': (0xc0100000, 0xc00000),
}
))

def u32be(b):
    return struct.unpack('>I', b)[0]


def fdt_props(blob):
    if len(blob) < 40 or u32be(blob[:4]) != 0xd00dfeed:
        raise ValueError('FDT magic missing')
    hdr = struct.unpack_from('>10I', blob)
    total, off_struct, off_strings, off_rsv = hdr[1:5]
    size_strings, size_struct = hdr[8:10]
    if not (40 <= total <= len(blob)) or off_struct+size_struct > total or off_strings+size_strings > total:
        raise ValueError('FDT header layout invalid')
    strings = blob[off_strings:off_strings+size_strings]
    p, nodes, off, end = [], {}, off_struct, off_struct+size_struct
    while off+4 <= end:
        tok = u32be(blob[off:off+4]); off+=4
        if tok == 1:
            zero = blob.find(b'\0', off, end)
            if zero < 0: raise ValueError('FDT node name truncated')
            p.append(blob[off:zero].decode('utf-8', 'replace'))
            off = (zero+4) & ~3
            nodes.setdefault('/'+'/'.join(x for x in p if x), {})
        elif tok == 2:
            if not p: raise ValueError('FDT node nesting invalid')
            p.pop()
        elif tok == 3:
            if off+8>end: raise ValueError('FDT property header truncated')
            size, name = struct.unpack_from('>II', blob, off); off+=8
            if off+size > end or name >= len(strings): raise ValueError('FDT property extends past buffer')
            zero = strings.find(b'\0',name)
            if zero<0: raise ValueError('FDT property key unterminated')
            key = strings[name:zero].decode('ascii')
            nodes['/'+'/'.join(x for x in p if x)][key] = blob[off:off+size]
            off=(off+size+3)&~3
        elif tok == 4: continue
        elif tok == 9: break
        else: raise ValueError(f'Unknown FDT token {tok}')
    return nodes


def validate_dtb(dtb):
    d=fdt_props(dtb)
    root=d.get('/', {})
    if b'lg,h918\0' not in root.get('compatible', b''):
        raise ValueError('DTB root compatible lacks lg,h918')
    for key, expected in STOCK_ID.items():
        if root.get(key) != expected:
            raise ValueError(f'H918 {key} mismatch: got {root.get(key, b"<missing>").hex()}, expected {expected.hex()}')
    memory = d.get('/memory@80000000', d.get('/memory', {}))
    reg = memory.get('reg', b'')
    if len(reg) != 32 or list(zip(*[iter(struct.unpack('>4Q', reg))]*2)) != RAM_BANKS:
        raise ValueError('DTB RAM banks differ from observed stock running FDT')
    fixed = {}
    for path,props in d.items():
        if not path.startswith('/reserved-memory/') or '/' in path[len('/reserved-memory/'):]: continue
        raw=props.get('reg')
        if raw is None: continue
        if len(raw) != 16: raise ValueError(f'Invalid reservation reg: {path}')
        fixed[path.rsplit('/',1)[-1]]=(struct.unpack_from('>Q',raw)[0],struct.unpack_from('>Q',raw,8)[0])
        if 'no-map' not in props: raise ValueError(f'Reservation missing no-map: {path}')
    if fixed != RESERVED_REGIONS:
        raise ValueError(f'Reserved map mismatch: missing={sorted(set(RESERVED_REGIONS)-set(fixed))}, extra={sorted(set(fixed)-set(RESERVED_REGIONS))}, other mismatch={sorted(k for k in set(fixed)&set(RESERVED_REGIONS) if fixed[k]!=RESERVED_REGIONS[k])}')
    ranges=sorted((a,a+s,n) for n,(a,s) in fixed.items())
    for (a,b,n),(c,e,m) in zip(ranges,ranges[1:]):
        if b>c: raise ValueError(f'Overlapping reserved regions: {n} / {m}')
    return {'dtb_model':root.get('model',b'').decode('utf-8','replace').rstrip('\0'),
            'board_id':'0x00000c08', 'fixed_reservations':len(fixed), 'ram_banks':len(RAM_BANKS)}


def align(size, page=PAGE): return ((size+page-1)//page)*page


def parse_stock(boot):
    if len(boot)!=PARTITION or boot[:8] != b'ANDROID!':
        raise ValueError('Expected 40 MiB legacy Android H918 boot partition image')
    ks,ka,rs,ra,ss,sa,tags,page,dt,osver=struct.unpack_from('<10I',boot,8)
    if page != PAGE or dt or ss or ka!=STOCK_KERNEL_ADDR or ra!=STOCK_RAMDISK_ADDR:
        raise ValueError('Unexpected stock boot header; refusing to reuse header')
    k0=page; r0=page+align(ks)
    if r0+rs>len(boot):raise ValueError('Stock boot payload truncated')
    kernel=boot[k0:k0+ks]; ramdisk=boot[r0:r0+rs]
    h=hashlib.sha1(kernel+struct.pack('<I',ks)+ramdisk+struct.pack('<I',rs)+struct.pack('<I',ss)).digest()
    if h!=boot[576:596]: raise ValueError('Stock boot header digest does not match kernel and ramdisk')
    dec=zlib.decompressobj(wbits=31)
    _ = dec.decompress(kernel)
    if not dec.eof: raise ValueError('Stock kernel does not contain complete gzip stream')
    dtbs=dec.unused_data; found=[]
    while dtbs:
        if len(dtbs)<8 or u32be(dtbs[:4])!=0xd00dfeed:raise ValueError('Unexpected data after stock kernel gzip')
        n=u32be(dtbs[4:8]);
        if n<40 or n>len(dtbs):raise ValueError('Stock appended DTB truncated')
        found.append(fdt_props(dtbs[:n]).get('/',{}))
        dtbs=dtbs[n:]
    if not any(all(x.get(k)==v for k,v in STOCK_ID.items()) for x in found):
        raise ValueError('No stock appended DTB matches H918 rev 1.0 board-id and PMIC ID')
    return {'header':boot[:PAGE], 'page':page, 'kernel_addr':ka, 'ramdisk_addr':ra,
            'tags_addr':tags, 'stock_dtbs':len(found), 'os_version_raw':osver, 'cmdline':boot[64:576],
            'stock_sha256':hashlib.sha256(boot).hexdigest(), 'original_kernel_size':ks,
            'original_ramdisk_size':rs}


def validate_image(image):
    if len(image)<64 or image[56:60]!=b'ARM\x64':
        raise ValueError('Expected uncompressed AArch64 Linux Image (ARM\\x64 magic at 0x38)')
    text_offset, image_size, flags = struct.unpack_from('<QQQ',image,8)
    if text_offset > 16*1024*1024 or (text_offset % PAGE):
        raise ValueError(f'Unexpected arm64 Image text_offset: 0x{text_offset:x}; review load-address assumptions')
    # This is only a conservative collision check. Qualcomm's gzip bootloader
    # may decompress at a different address than the legacy boot-header value.
    potential_decompressed_addr=(STOCK_KERNEL_ADDR & ~((2*1024*1024)-1))+text_offset
    available=min(STOCK_RAMDISK_ADDR-STOCK_KERNEL_ADDR,
                  STOCK_RAMDISK_ADDR-potential_decompressed_addr)
    footprint=max(len(image),image_size)
    if footprint>=available:
        raise ValueError(f'Kernel Image footprint {footprint} B exceeds conservative ramdisk gap {available} B; do NOT repackage at stock addresses')
    if available-footprint < 1024*1024:
        raise ValueError('Less than 1 MiB conservative decompressed Image headroom to ramdisk')
    return {'Image_bytes':len(image), 'Image_header_image_size':image_size,
            'Image_header_text_offset':text_offset, 'Image_flags':flags,
            'boot_header_kernel_addr':STOCK_KERNEL_ADDR,
            'possible_decompressed_addr':potential_decompressed_addr,
            'conservative_gap_bytes':available,
            'remaining_headroom_bytes':available-footprint}


def validate_ramdisk(b):
    if len(b)<20 or b[:2]!=b'\x1f\x8b':raise ValueError('Expected gzip-compressed diagnostic cpio initramfs')
    contents=gzip.decompress(b)
    if not contents.startswith(b'070701'):raise ValueError('Expected newc cpio archive inside initramfs')
    if STOCK_RAMDISK_ADDR+len(b)>0x84201000:raise ValueError('Ramdisk overlaps LG panel-splash reservation')
    return {'compressed_bytes':len(b),'uncompressed_bytes':len(contents)}


def make_candidate(stock, kernel, dtb, ramdisk):
    # Legacy LG arrangement: gzip-compressed Image then FDT appended as part of kernel section.
    encoded=gzip.compress(kernel, compresslevel=9,mtime=0)
    payload=encoded+dtb
    image_size=PAGE+align(len(payload))+align(len(ramdisk))
    if image_size>PARTITION:raise ValueError(f'Boot payload exceeds the 40 MiB partition: {image_size}')
    header=bytearray(stock['header'])
    struct.pack_into('<I',header,8,len(payload))
    struct.pack_into('<I',header,16,len(ramdisk))
    digest=hashlib.sha1(payload+struct.pack('<I',len(payload))+ramdisk+struct.pack('<I',len(ramdisk))+struct.pack('<I',0)).digest()
    header[576:608]=digest+b'\0'*12
    result=bytearray(PARTITION)
    result[:PAGE]=header
    result[PAGE:PAGE+len(payload)]=payload
    ramdisk_off=PAGE+align(len(payload))
    result[ramdisk_off:ramdisk_off+len(ramdisk)]=ramdisk
    return bytes(result), len(encoded), len(payload)


def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--stock-boot',required=True,type=Path)
    ap.add_argument('--image',required=True,type=Path)
    ap.add_argument('--dtb',required=True,type=Path)
    ap.add_argument('--ramdisk',required=True,type=Path)
    ap.add_argument('--output',type=Path,help='EXPLICIT opt-in: write an offline candidate boot.img; never flash this stage')
    ap.add_argument('--report',type=Path,help='Write a JSON preflight report (no private boot arguments)')
    args=ap.parse_args()
    try:
        stock=parse_stock(args.stock_boot.read_bytes())
        image=args.image.read_bytes(); dtb=args.dtb.read_bytes();ramdisk=args.ramdisk.read_bytes()
        d=validate_dtb(dtb);i=validate_image(image);r=validate_ramdisk(ramdisk)
        candidate, gz_size, payload_size=make_candidate(stock,image,dtb,ramdisk)
        # Confirm format and digest of the in-memory candidate.
        candidate_stock=parse_candidate(candidate)
        print(f'PASS: stock boot header validated (v0, {PARTITION//1048576} MiB, {stock["stock_dtbs"]} appended DTBs)')
        print(f'PASS: H918 DTB board-ID / PMIC-ID / RAM banks / {d["fixed_reservations"]} fixed reservations')
        print(f'PASS: ARM64 Image load footprint {max(len(image),i["Image_header_image_size"]):,} bytes, headroom {i["remaining_headroom_bytes"]:,} bytes')
        print(f'PASS: gzip newc diagnostic initramfs ({r["compressed_bytes"]:,} bytes)')
        print(f'PASS: offline candidate structural digest; gzip={gz_size:,} bytes, gzip+DTB={payload_size:,} bytes')
        print('NOT VERIFIED: bootloader acceptance, early console, recovery route, runtime firmware carveouts, actual boot')
        report={'stock_sha256':stock['stock_sha256'],'stock_appended_dtbs':stock['stock_dtbs'],
                'dtb':d,'kernel':i,'initramfs':r,
                'candidate_sha256':hashlib.sha256(candidate).hexdigest(),
                'candidate_kernel_payload_bytes':payload_size,
                'candidate_partition_bytes':len(candidate),'boot_tested':False,'flash_ready':False}
        if args.report:
            args.report.parent.mkdir(parents=True,exist_ok=True)
            args.report.write_text(json.dumps(report,indent=2)+'\n')
            print(f'JSON report: {args.report}')
        if args.output:
            try:
                with args.output.open('xb') as f:f.write(candidate)
            except FileExistsError:
                raise ValueError(f'Output exists, refusing overwrite: {args.output}')
            print(f'Wrote OFFLINE ONLY candidate: {args.output} ({len(candidate):,} bytes)')
            print('DO NOT flash, fastboot boot, or reboot into this image at this stage.')
    except (ValueError,OSError,struct.error,EOFError,zlib.error) as e:
        print('FAIL:',e,file=sys.stderr);return 1
    return 0


def parse_candidate(data):
    if len(data)!=PARTITION or data[:8]!=b'ANDROID!':raise ValueError('Candidate partition size/header invalid')
    ks,ka,rs,ra,ss,sa,tags,page,dt,osver=struct.unpack_from('<10I',data,8)
    if page!=PAGE or dt!=0 or ss!=0:raise ValueError('Candidate header changed legacy assumptions')
    kern=data[PAGE:PAGE+ks];rp=PAGE+align(ks);ram=data[rp:rp+rs]
    digest=hashlib.sha1(kern+struct.pack('<I',ks)+ram+struct.pack('<I',rs)+struct.pack('<I',ss)).digest()
    if data[576:596]!=digest:raise ValueError('Candidate SHA-1 header does not verify')
    decomp=zlib.decompressobj(31); _=decomp.decompress(kern)
    if not decomp.eof or decomp.unused_data[:4]!=bytes.fromhex('d00dfeed'):
        raise ValueError('Candidate kernel is not gzip followed by a DTB')
    if u32be(decomp.unused_data[4:8])!=len(decomp.unused_data):raise ValueError('Candidate appended DTB size mismatch')
    return True

if __name__=='__main__':sys.exit(main())

# H918-RPROC04-VALIDATOR-RESTORED
