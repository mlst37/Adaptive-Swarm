"""Finished results can live on a redirected desktop. The live journal never does."""
import os
from pathlib import Path
import time,zipfile
from .store import HOME,read,report,atomic

def desktop():
    if os.name=='nt':
        try:
            import winreg
            key=r'Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders'
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,key) as handle:
                value=winreg.QueryValueEx(handle,'Desktop')[0]
            p=Path(os.path.expandvars(value))
            if p.is_absolute():return p
        except (OSError,ValueError,TypeError):pass
    return Path.home()/'Desktop'

def location(folder,home=HOME,backup=False):
    data=read(folder/'session.json',{})
    root=home/'exports' if backup else desktop()/'DatsEscape'
    mode='Training' if data.get('mode')=='Training' else 'Tournament'
    server='final' if data.get('server')=='final' else 'test'
    return root/(folder.name+'_'+mode+'_'+server)

def archive_results(folder,home=HOME):
    from tools import export
    error=''
    stamp=str(time.time_ns())
    for backup in [False,True]:
        try:
            where=location(folder,home,backup)
            path=export(folder,where/('DatsEscape_'+stamp+'.zip'),home)
            with zipfile.ZipFile(path) as z:
                for name in ('rounds.csv','learning.json','heartbeat.json','status.json'):
                    if name in z.namelist():atomic(where/name,z.read(name))
                for name in z.namelist():
                    if name.startswith('maps/'):atomic(where/Path(name).name,z.read(name))
            report(folder/'export.json',dict(path=str(path),fallback=backup,problem=error))
            return path
        except Exception as exc:
            error=type(exc).__name__+' '+str(exc)[:155]
            report(folder/'export.json',dict(problem=error,fallback=backup))
    raise OSError(error)
