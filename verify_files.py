"""Verify the shipped source and measured reports. No network."""
from pathlib import Path
import hashlib
import sys

def verify():
    root=Path(__file__).resolve().parent
    errors=[];n=0
    for line in (root/'SHA256SUMS.txt').read_text('utf-8').splitlines():
        expected,name=line.split('  ',1)
        p=root/name
        n+=1
        if not p.is_file() or hashlib.sha256(p.read_bytes()).hexdigest()!=expected:
            errors.append(name)
    if errors:
        print("Changed/missing:",errors)
        return 1
    print('SHA-256 OK:',n)
    return 0
if __name__=='__main__':sys.exit(verify())

