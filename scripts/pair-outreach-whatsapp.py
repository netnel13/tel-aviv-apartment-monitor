#!/usr/bin/env python3
"""Show a private, refreshing pairing QR without starting an AI gateway."""
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import zlib

BASE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE))
from apartment_monitor.outreach import root


def png(matrix, destination):
    scale, border = 7, 4
    size = (len(matrix) + border * 2) * scale
    rows = []
    for y in range(size):
        row = bytearray([0])
        for x in range(size):
            r, c = y // scale - border, x // scale - border
            dark = 0 <= r < len(matrix) and 0 <= c < len(matrix) and matrix[r][c]
            row.append(0 if dark else 255)
        rows.append(bytes(row))
    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    destination.write_bytes(b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', size,size,8,0,0,0,0)) + chunk(b'IDAT',zlib.compress(b''.join(rows))) + chunk(b'IEND',b''))
    destination.chmod(0o600)


def main():
    os.umask(0o077)
    node=shutil.which('node')
    if not node:raise SystemExit('Node.js required')
    source=BASE/'monitor-data/hermes-source/scripts/whatsapp-bridge'
    session=root()/'whatsapp-session'
    session.mkdir(parents=True,exist_ok=True,mode=0o700)
    image=root()/'whatsapp-pair.png'
    child=subprocess.Popen([node,str(source/'bridge.js'),'--session',str(session),'--pair-only','--pair-json'],stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True)
    try:
        for line in child.stdout:
            try:event=json.loads(line)
            except ValueError:continue
            if event.get('event')=='qr':
                code="const QR=require(process.argv[1]); let s='';process.stdin.on('data',d=>s+=d);process.stdin.on('end',()=>{const q=new QR(-1,1);q.addData(s);q.make();process.stdout.write(JSON.stringify(q.modules));});"
                result=subprocess.run([node,'-e',code,str(source/'node_modules/qrcode-terminal/vendor/QRCode')],input=event['qr'],text=True,capture_output=True,check=True)
                png(json.loads(result.stdout),image)
                print('Scan the updated QR: '+str(image),flush=True)
            elif event.get('event')=='connected':
                image.unlink(missing_ok=True)
                print('WhatsApp linked. Pairing QR deleted.',flush=True)
            elif event.get('event')=='error':
                print('Pairing failed; restart pairing.',flush=True)
        raise SystemExit(child.wait())
    finally:
        if child.poll() is None:child.terminate()
        image.unlink(missing_ok=True)

if __name__=='__main__':main()
