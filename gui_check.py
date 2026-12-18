"""Real Qt widgets, replay and simulated live DB. Uses no game service."""
import os
os.environ['QT_QPA_PLATFORM']='offscreen'
import tempfile
from gui import *
from PyQt5.QtTest import QTest
from PyQt5.QtCore import QPoint
from tests.test_extended import recorder
from statistics import median

def test():
    app=QApplication.instance() or QApplication([])
    with tempfile.TemporaryDirectory() as tmp:
        home=Path(tmp)
        w=Window(home)
        w.timer.stop()
        w.resize(1360,768)
        w.show()
        app.processEvents()
        w.tabs[3].click()
        app.processEvents()
        assert w.current['a']['turnNo']==73
        mid=list(entities(w.current['a']))[2]
        pt=w.canvas.pt(pos(entities(w.current['a'])[mid])).toPoint()
        QTest.mouseClick(w.canvas,Qt.LeftButton,pos=pt)
        app.processEvents()
        assert w.selected==mid and '7 из 7' in w.info.toPlainText()
        image=w.grab()
        assert image.width()>=1300
        if os.environ.get('SWARM_CAPTURE'):image.save(os.environ['SWARM_CAPTURE'])
        old=w.canvas.zoom
        w.canvas.scale(1.25)
        assert w.canvas.zoom>old
        w.canvas.fit('all')
        assert w.canvas.zoom<1
        w.canvas.fit('team')
        for s in w.canvas.layers:w.layer(s,False);w.layer(s,True)
        times=[]
        for i in range(1,26):
            start=time.perf_counter();w.slider.setValue(i)
            app.processEvents()
            assert w.current['a']['turnNo']==59+i
            times.append((time.perf_counter()-start)*1000)
        w.shift(-1)
        w.playbutton.click();QTest.qWait(240)
        assert w.slider.value()==25
        for n,t,task in [(2,225,'escape'),(1,292,'return')]:
            w.listing.setCurrentIndex(n);app.processEvents()
            assert w.current['a']['turnNo']==t
            assert w.current['decisions'][w.selected]['task']==task
            assert 'без отправки' in w.info.toPlainText()
        if os.environ.get('SWARM_CORNER'):w.grab().save(os.environ['SWARM_CORNER'])
        w.tabs[0].click();app.processEvents()
        assert w.current is None
        d=Start(w,home);d.token.setText('offline')
        d.mode.setCurrentIndex(1);d.server.setCurrentIndex(1)
        assert not d.go.isEnabled()
        d.server.setCurrentIndex(0)
        assert d.go.isEnabled() and d.hours.isEnabled()
        d.mode.setCurrentIndex(0)
        assert not d.hours.isEnabled()
        d.close()
        f=recorder(home)
        w.attach();app.processEvents()
        assert w.current['a']['turnNo']==6
        for tab in range(5):w.tabs[tab].click();app.processEvents();assert not w.grab().isNull()
        assert w.rounds.rowCount()==1
        w.tabs[3].click();w.slider.setValue(2)
        assert w.current['a']['turnNo']==2
        w.close();app.processEvents()
        assert not (f/'stop').exists()
        again=Window(home);again.show();app.processEvents()
        assert again.current['a']['turnNo']==6
        again.close()
        print('GUI OK • 5 tabs, Qt mouse click, 25 replay frames, 2 offline plans, 2 modes, reconnect, close')
        print('ms median %.2f p95 %.2f'%(median(times),sorted(times)[23]))

if __name__=='__main__':test()

