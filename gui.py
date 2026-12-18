"""Independent offline Qt observer. No HTTP, no in-process game loop."""
from __future__ import annotations
import gzip
import json
import os
import subprocess
import sys
import time
import math
from pathlib import Path
from datetime import datetime
from PyQt5.QtCore import Qt, QPointF, QRectF, QTimer, QSize
from PyQt5.QtGui import QPainter,QPen,QColor,QPolygonF,QFont,QIcon
from PyQt5.QtWidgets import (QApplication,QWidget,QMainWindow,QLabel,QFrame,QVBoxLayout,
    QHBoxLayout,QGridLayout,QPushButton,QStackedWidget,QTableWidget,QTableWidgetItem,
    QHeaderView,QComboBox,QLineEdit,QDoubleSpinBox,QMessageBox,QSlider,QFileDialog,
    QAbstractItemView,QDialog,QDialogButtonBox,QPlainTextEdit,QCheckBox,QSizePolicy)
from swarm.models import pos,points,entities,rows,FACING,pocket,equip,ITEMS,capacity,md
from swarm.store import ROOT,HOME,read,readonly,replay,model
from swarm.plan import NAMES
from swarm.results import desktop, location
from swarm.world import travel

C={'bg':'#0a111d','panel':'#131e2f','edge':'#2c3b50','dim':'#9fb5cf','ink':'#edf4ff',
   'mint':'#56e6c6','sky':'#82baff','gold':'#ffc377','red':'#ff868c'}
STYLE="""
QWidget{background:#0b1220;color:#e3edf9;font: 10pt "Segoe UI","DejaVu Sans";}
QLabel{background:transparent;}
QFrame#card,QWidget#card {background:#131e2f;border:1px solid #29394e;border-radius:12px;}
QLabel[muted="true"] {color:#a1b5cc;font-size:9pt;}
QLabel#brand {color:#62e8c9;font-weight:700;font-size:15pt;}
QLabel#title {font-size:13pt;font-weight:600;}
QLabel#num {font-size:14pt;font-weight:600;color:#f2f6ff;}
QPushButton, QComboBox,QLineEdit,QDoubleSpinBox {background:#1b2b40;border:1px solid #334661;
  border-radius:6px;padding:6px 10px; min-height:17px;}
QPushButton:hover{background:#284260;border-color:#6292bc;}
QPushButton:checked{background:#16413f;color:#68f0cb;border-color:#277364;}
QPushButton:disabled,QComboBox:disabled{color:#64758d;}
QPushButton#primary{background:#5ce4c5;color:#09241f;font-weight:700;}
QPushButton#stop {color:#ff979a;}
QTableWidget,QPlainTextEdit{border:none;background:#131e2f;outline:0;selection-background-color:#1d474c;selection-color:#8fffe9;}
QHeaderView::section{border:0;border-bottom:1px solid #324154;background:#131e2f;color:#a8bed7;padding:6px;}
QTableWidget::item{border-bottom:1px solid #223044;padding:2px;}
QToolTip{color:#eef5ff;background:#152236;border:1px solid #465773;}
QSlider::groove:horizontal{height:5px;background:#35475e;border-radius:2px;}
QSlider::handle:horizontal{height:14px;width:14px;background:#57e7c7;border-radius:7px;margin:-5px 0;}
QSlider::sub-page:horizontal{background:#53d9be;}
QScrollBar:vertical {background:#0b1422;width:10px;}
QScrollBar::handle:vertical {background:#35475e;min-height:18px;border-radius:4px;}
"""
def label(text='',name='',muted=False):
    a=QLabel(text)
    a.setTextFormat(Qt.PlainText)
    a.setObjectName(name)
    if muted:a.setProperty('muted',True)
    return a

def button(text,callback,name=''):
    q=QPushButton(text);q.setObjectName(name)
    q.clicked.connect(lambda _:callback())
    return q

def box(host=None,h=False,gap=9,margin=0):
    layout=QHBoxLayout(host) if h else QVBoxLayout(host)
    layout.setSpacing(gap);layout.setContentsMargins(margin,margin,margin,margin)
    return layout

def card(parent,stretch=0):
    f=QFrame();f.setObjectName('card')
    parent.addWidget(f,stretch)
    return box(f,margin=12)

def table(titles):
    t=QTableWidget(0,len(titles));t.setHorizontalHeaderLabels(titles)
    t.verticalHeader().hide();t.setShowGrid(False)
    t.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
    t.setEditTriggers(QAbstractItemView.NoEditTriggers)
    t.setSelectionBehavior(QAbstractItemView.SelectRows)
    t.setSelectionMode(QAbstractItemView.SingleSelection)
    t.verticalHeader().setDefaultSectionSize(32)
    return t

def fill(t,data):
    t.setRowCount(len(data))
    for j,row in enumerate(data):
        for k,x in enumerate(row):
            v=QTableWidgetItem(str(x));v.setTextAlignment(Qt.AlignCenter)
            v.setToolTip(str(x));t.setItem(j,k,v)

class Map(QWidget):
    def __init__(self,select):
        super().__init__()
        self.select=select
        self.f=None;self.mid=None;self.center=(0.,0.);self.zoom=16
        self.mode='team';self.drag=None;self.delta=0
        self.setMouseTracking(True)
        self.setMinimumSize(310,250)
        self.setSizePolicy(QSizePolicy.Expanding,QSizePolicy.Expanding)
        self.layers={'pred':True,'plans':True,'actual':True,'items':True}
        self.visible=set();self.index={}
    def bind(self,f,mid):
        self.f=f;self.mid=mid
        self.visible=points(f['a'],'cells')
        self.index={}
        for kind in ('free','walls'):
            for q in f.get(kind,[]):
                self.index.setdefault((q[0]//24,q[1]//24),[]).append((tuple(q),kind))
        self.fit(self.mode)
    def fit(self,mode):
        self.mode=mode
        if not self.f:return
        a=self.f['a']
        pts=list(map(pos,entities(a).values()))
        if mode=='all':
            if a.get('size'):
                w,h=a['size'];pts=[(0,0),(w-1,h-1)]
            else:pts=self.f['free'] or pts
        if mode=='mouse' and self.mid in entities(a):
            self.center=pos(entities(a)[self.mid]);self.zoom=26
        elif mode!='manual' and pts:
            xs,ys=zip(*pts)
            self.center=((min(xs)+max(xs))/2,(min(ys)+max(ys))/2)
            self.zoom=max(.07,min(32,self.width()/(max(xs)-min(xs)+14),self.height()/(max(ys)-min(ys)+15)))
        self.update()
    def resizeEvent(self,event):self.fit(self.mode)
    def pt(self,q):
        return QPointF(self.width()/2+(q[0]-self.center[0])*self.zoom,self.height()/2+(q[1]-self.center[1])*self.zoom)
    def cell(self,p):
        return self.center[0]+(p.x()-self.width()/2)/self.zoom,self.center[1]+(p.y()-self.height()/2)/self.zoom
    def scale(self,k,anchor=None):
        anchor=anchor or self.rect().center()
        old=self.cell(anchor)
        self.zoom=max(.07,min(65,self.zoom*k))
        new=self.cell(anchor)
        self.center=(self.center[0]+old[0]-new[0],self.center[1]+old[1]-new[1])
        self.mode='manual';self.update()
    def wheelEvent(self,e):self.scale(1.25**(e.angleDelta().y()/120),e.pos())
    def mousePressEvent(self,e):self.drag=e.pos();self.delta=0
    def mouseMoveEvent(self,e):
        if self.drag is not None:
            v=e.pos()-self.drag;self.delta+=v.manhattanLength()
            self.center=(self.center[0]-v.x()/self.zoom,self.center[1]-v.y()/self.zoom)
            self.drag=e.pos();self.mode='manual';self.update()
        if self.f:
            q=tuple(map(round,self.cell(e.pos())))
            tips=[str(q)]
            for k in ITEMS:
                if q in points(self.f['a'],k):tips.append(k)
            for x in rows(self.f['a'],'enemy'):
                if q==pos(x):tips.append('Враг • HP '+str(x.get('hp'))+' • рывок '+str(x.get('dashCooldown')))
            self.setToolTip('   '.join(tips))
    def mouseReleaseEvent(self,e):
        if self.f and self.drag is not None and self.delta<6:
            m=entities(self.f['a'])
            if m:
                mid=min(m,key=lambda k:(self.pt(pos(m[k]))-e.pos()).manhattanLength())
                if (self.pt(pos(m[mid]))-e.pos()).manhattanLength()<max(13,self.zoom):
                    self.select(mid)
        self.drag=None

    def paintEvent(self,event):
        p=QPainter(self)
        p.fillRect(self.rect(),QColor('#0a1422'))
        if not self.f:
            p.setPen(QColor(C['dim']))
            p.drawText(self.rect(),Qt.AlignCenter,'Ожидание сессии  ·  откройте «Повторы» для примера')
            return
        f=self.f;a=f['a'];z=self.zoom
        x1,y1=self.cell(self.rect().topLeft());x2,y2=self.cell(self.rect().bottomRight())
        def inside(q):return x1-1<=q[0]<=x2+1 and y1-1<=q[1]<=y2+1
        def tile(q,col,s=1):
            o=self.pt(q);u=max(1,z*s)
            p.fillRect(QRectF(o.x()-u/2,o.y()-u/2,u,u),QColor(col))
        def trail(pts,col,width,dash=False):
            if len(pts)<2:return
            p.setBrush(Qt.NoBrush);p.setPen(QPen(QColor(col),width,Qt.DashLine if dash else Qt.SolidLine,Qt.RoundCap))
            p.drawPolyline(QPolygonF([self.pt(q) for q in pts]))
        def badge(q,text,color,r=8):
            b=self.pt(q)
            p.setBrush(QColor(color));p.setPen(QPen(QColor(C['bg']),1.3));p.drawEllipse(b,r,r)
            if r>5:
                p.setPen(QColor('#0d1926'))
                p.setFont(QFont('Segoe UI',max(7,int(r*.84)),QFont.Bold))
                p.drawText(QRectF(b.x()-r-1,b.y()-r,r*2+2,r*2),Qt.AlignCenter,text)
        if z>10:
            p.setPen(QColor('#233950'))
            for x in range(math.floor(x1),math.ceil(x2)):
                for y in range(math.floor(y1),math.ceil(y2)):p.drawPoint(self.pt((x,y)))
        for (bx,by),data in self.index.items():
            if bx*24>x2+1 or (bx+1)*24<x1-1 or by*24>y2+1 or (by+1)*24<y1-1:continue
            for q,k in data:
                if inside(q):tile(q,'#455b77' if k=='walls' else '#284967' if q in self.visible else '#192d42',.97 if z>=9 else 1)
        p.setRenderHint(QPainter.Antialiasing,True)
        for q in f.get('target',[]):
            if inside(q):tile(q,'#32745e' if f.get('confirmed') else '#36416c',.86)
        if self.layers['pred']:
            for q,(kind,t) in f['traps']:
                if inside(q):
                    left=max(0,t+6-a['turnNo'])
                    badge(q,str(left) if left else ('Л' if kind=='hatch' else 'Т'),C['dim'] if left else C['red'])
            for line,future,age,exact in f['traces']:
                for q in line:
                    if inside(q):tile(q,'#57412d' if exact or not age else '#433747',.78)
                trail(future,'#b48455',1,True);trail(line,C['gold'],2.4,True)
                if inside(line[0]):badge(line[0],str(age) if age else '●',C['gold'],max(4,min(9,z*.4)))
        if self.layers['items']:
            for k,ch in zip(ITEMS,['₵','С','Са','П','Б','К','?']):
                for q in points(a,k):
                    if inside(q):badge(q,ch,C['gold'] if k in ('coins','cheese') else '#cda3ff',max(4,min(10,z*.4)))
        own=entities(a)
        if self.layers['actual']:
            for mid,path in f['actual'].items():
                if mid==self.mid:trail(path,'#c6daff',3)
        if self.layers['plans']:
            for mid,d in f['decisions'].items():
                if mid not in own:continue
                cmd=d.get('cmd',{})
                path=[pos(own[mid])]+travel(cmd)
                if mid==self.mid:
                    trail(path,C['mint'],3.8,True)
                    if len(path)>1:tile(path[-1],C['mint'],.32)
                    if 'target' in cmd:trail([path[-1],cmd['path'][-1]],C['red'],2)
                elif z>4:trail(path,'#76a3d8',1.25,True)
        for idx,m in enumerate(list(own.values())+list(entities(a,'enemy').values())):
            q=pos(m)
            if not inside(q):continue
            e=idx>=len(own);selected=m['id']==self.mid
            col=C['red'] if e else C['mint'] if selected else C['sky']
            b=self.pt(q);r=max(4,min(13,z*.48))
            badge(q,'!' if e else str(idx+1),col,r)
            if selected:
                p.setBrush(Qt.NoBrush);p.setPen(QPen(QColor(col),1.6));p.drawEllipse(b,r+3,r+3)
            if z>=10:
                dx,dy=FACING[m['facing']]
                p.setBrush(QColor(col));p.setPen(Qt.NoPen)
                p.drawPolygon(QPolygonF([QPointF(b.x()+dx*l+dy*g,b.y()+dy*l-dx*g)
                              for l,g in ((r+3,4),(r+9,0),(r+3,-4))]))
        if z>11 and self.mid in own and self.layers['plans']:
            q=self.pt(pos(own[self.mid]))
            d=f['decisions'].get(self.mid,{})
            text='№ %d    '%(list(own).index(self.mid)+1)+NAMES.get(d.get('task'),'—')
            p.setFont(QFont('Segoe UI',9,QFont.Bold))
            width=p.fontMetrics().horizontalAdvance(text)+20
            if 0<q.x()<self.width() and 0<q.y()<self.height():
                x=q.x()-width-26 if q.x()>width+28 else q.x()+24
                y=max(4,q.y()-33)
                p.setPen(QPen(QColor('#267664'),1));p.setBrush(QColor('#103638'))
                p.drawRoundedRect(QRectF(x,y,width,25),5,5)
                p.setPen(QColor(C['mint']));p.drawText(QRectF(x,y,width,25),Qt.AlignCenter,text)
        p.setPen(QColor('#aec4dc'));p.setFont(QFont('Segoe UI',9))
        p.drawText(10,20,'X %d   Y %d     %.1f px/кл.'%(*self.center,z))
        if a.get('size') and self.mode!='all' and self.width()>480:
            w,h=a['size'];x=self.width()-113;y=10;k=97/max(w,h)
            p.fillRect(QRectF(x-5,y-4,107,107),QColor('#101c2e'))
            p.setBrush(Qt.NoBrush);p.setPen(QColor('#577293'))
            p.drawEllipse(QRectF(x,y,k*w,k*h))
            p.setPen(QPen(QColor(C['sky']),1))
            for q in f['free'][::max(1,len(f['free'])//2500)]:p.drawPoint(QPointF(x+k*q[0],y+k*q[1]))
            p.setPen(QPen(QColor(C['mint']),1.5));p.setBrush(Qt.NoBrush)
            p.drawRect(QRectF(x+max(0,x1)*k,y+max(0,y1)*k,max(4,min(w,x2)-max(0,x1))*k,
                              max(4,min(h,y2)-max(0,y1))*k))


class Start(QDialog):
    def __init__(self,parent,home):
        super().__init__(parent)
        self.setWindowTitle('Новая сессия')
        self.resize(490,400)
        v=box(self,margin=22)
        self.mode=QComboBox();self.mode.addItems(['Tournament','Training'])
        self.server=QComboBox();self.server.addItems(['Тренировочный','Финальный'])
        self.hours=QDoubleSpinBox();self.hours.setRange(.01,168);self.hours.setValue(12);self.hours.setSuffix(' ч')
        self.profiles=QComboBox()
        self.profiles.addItems(['A0','C1']+[p.stem for p in sorted((home/'releases').glob('B_*.json'))])
        self.token=QLineEdit();self.token.setEchoMode(QLineEdit.Password)
        self.hint=label();self.hint.setWordWrap(True)
        for t,x in [('Интеллект',self.mode),('Сервер',self.server),('Профиль',self.profiles),
                    ('Длительность Training',self.hours),('Токен команды • только в памяти',self.token)]:
            v.addWidget(label(t,muted=True));v.addWidget(x)
        v.addWidget(self.hint)
        self.go=button('Начать',self.accept,'primary')
        v.addWidget(self.go)
        self.mode.currentIndexChanged.connect(self.check)
        self.server.currentIndexChanged.connect(self.check)
        self.token.textChanged.connect(self.check)
        self.check()
    def check(self,*_):
        train=self.mode.currentIndex()==1;final=self.server.currentIndex()==1
        self.hours.setEnabled(train)
        self.hint.setText('Training на финале запрещён' if train and final else
                          ('ФИНАЛ • проверьте профиль и отсутствие второго клиента' if final else
                           'Закрытие окна не останавливает запущенную сессию.'))
        self.go.setEnabled(bool(self.token.text().strip()) and not (train and final))


class Window(QMainWindow):
    sections=['Сессия','Раунды','Обучение','Повторы','Диагностика']
    def __init__(self,home=HOME):
        super().__init__()
        self.home=home;self.setWindowTitle('Adaptive Swarm Final 4.1  •  DatsEscape')
        self.resize(1360,845);self.setMinimumSize(1040,655)
        self.setStyleSheet(STYLE)
        self.live=None;self.folder=None;self.session={};self.selected=None;self.current=None
        self.position=0;self.last_key=None;self.children_proc=[];self.opened=time.time()
        self.sample=[];self.last_live=None;self.replaying=False
        host=QWidget();self.setCentralWidget(host)
        root=box(host,margin=14,gap=10)
        head=box(h=True);root.addLayout(head)
        head.addWidget(label('Adaptive Swarm','brand'));head.addWidget(label('4.1 FINAL',muted=True))
        head.addSpacing(15)
        self.tabs=[]
        for i,s in enumerate(self.sections):
            b=button(s,lambda i=i:self.tab(i));b.setCheckable(True)
            self.tabs.append(b);head.addWidget(b)
        head.addStretch()
        self.mark=label('Нет подключения');self.mark.setStyleSheet('color:#74e4cb;font-weight:600;')
        head.addWidget(self.mark)
        head.addWidget(button('Запуск',self.launch,'primary'))
        self.actions=QWidget();actions=box(self.actions,True);root.addWidget(self.actions)
        self.status=label('',muted=True);self.status.setMinimumWidth(15);actions.addWidget(self.status,1)
        actions.addWidget(button('Подключиться',self.attach))
        actions.addWidget(button('Экспорт ZIP',self.export))
        actions.addWidget(button('Результаты',self.open_results))
        actions.addWidget(button('Завершить…',self.stop,'stop'))
        self.stack=QStackedWidget();root.addWidget(self.stack,1)
        game=QWidget();self.stack.addWidget(game);v=box(game)
        self.nums=[]
        strip=box(h=True);v.addLayout(strip)
        for title in ['Раунд','Ход','Шаги','Груз / сдано','Сыр','Счёт','Расчёт','До хода*']:
            column=box(gap=1);strip.addLayout(column,2 if title=='Раунд' else 1)
            column.addWidget(label(title.upper(),muted=True));n=label('—','num');column.addWidget(n);self.nums.append(n)
        self.outcome=label('',muted=True);v.addWidget(self.outcome)
        mid=box(h=True,gap=12);v.addLayout(mid,1)
        left=card(mid,18);right=card(mid,10)
        mh=box(h=True,gap=6);left.addLayout(mh)
        mh.addWidget(label('Лабиринт','title'));mh.addStretch()
        self.canvas=Map(self.select)
        for title,mode in [('Вся карта','all'),('Отряд','team'),('Мышь','mouse')]:
            mh.addWidget(button(title,lambda mode=mode:self.canvas.fit(mode)))
        mh.addWidget(button('−',lambda:self.canvas.scale(.8)))
        mh.addWidget(button('+',lambda:self.canvas.scale(1.25)))
        left.addWidget(self.canvas,1)
        layerbar=box(h=True);left.addLayout(layerbar)
        for k,t in [('items','Добыча'),('pred','Угрозы'),('plans','План'),('actual','Факт')]:
            c=QCheckBox(t);c.setChecked(True);c.toggled.connect(lambda on,k=k:self.layer(k,on))
            layerbar.addWidget(c)
        layerbar.addStretch()
        leg=label('Синий — свои    •    ! враг    •    Л люк    •    Т телепорт    •    ● шар    •    ? мешок',muted=True)
        leg.setWordWrap(True);left.addWidget(leg)
        self.team=label('Отряд','title');right.addWidget(self.team)
        self.roster=table(['№','HP','Мон.','Сыр','Слот','Задача'])
        self.roster.horizontalHeader().setSectionResizeMode(5,QHeaderView.ResizeToContents)
        self.roster.horizontalHeader().setMinimumSectionSize(26)
        self.roster.cellClicked.connect(self.pick_row)
        right.addWidget(self.roster,2)
        self.focus=label('Выберите мышь','title');right.addWidget(self.focus)
        self.info=QPlainTextEdit();self.info.setReadOnly(True);self.info.setMinimumHeight(113)
        right.addWidget(self.info,1)
        self.playbar=QWidget()
        timeline=box(self.playbar,True)
        self.listing=QComboBox();self.listing.setMinimumWidth(196)
        self.listing.currentIndexChanged.connect(self.open_history)
        timeline.addWidget(self.listing)
        self.playbutton=button('Пуск',self.toggle)
        timeline.addWidget(button('‹',lambda:self.shift(-1)));timeline.addWidget(self.playbutton)
        timeline.addWidget(button('›',lambda:self.shift(1)))
        self.mult=QComboBox();self.mult.addItems(['0.5×','1×','2×','5×','10×']);self.mult.setCurrentIndex(1)
        timeline.addWidget(self.mult)
        self.slider=QSlider(Qt.Horizontal)
        self.slider.valueChanged.connect(self.seek);timeline.addWidget(self.slider,1)
        self.counter=label('');timeline.addWidget(self.counter)
        timeline.addWidget(button('Кадр PNG',self.save_image))
        v.addWidget(self.playbar)
        self.playtimer=QTimer(self);self.playtimer.timeout.connect(lambda:self.shift(1))
        self.rounds=table(['Раунд','Кадры','Шаги','>500','Счёт','Бой','Гибели','Штраф','Сдачи','Пропуски'])
        self.rounds.horizontalHeader().setSectionResizeMode(0,QHeaderView.ResizeToContents)
        self.stack.addWidget(self.rounds)
        self.learn=QPlainTextEdit();self.diag=QPlainTextEdit()
        for x in (self.learn,self.diag):
            x.setReadOnly(True);x.setStyleSheet('font-size:11pt;padding:12px;')
            self.stack.addWidget(x)
        self.timer=QTimer(self);self.timer.timeout.connect(self.refresh)
        self.timer.start(800)
        self.tab(0)
        self.attach()

    def layer(self,k,on):self.canvas.layers[k]=on;self.canvas.update()
    def tab(self,i):
        for j,b in enumerate(self.tabs):b.setChecked(i==j)
        self.playtimer.stop();self.playbutton.setText('Пуск')
        self.replaying=i==3
        self.playbar.setVisible(self.replaying)
        self.stack.setCurrentIndex([0,1,2,0,3][i])
        if self.replaying:
            self.listing.blockSignals(True)
            self.listing.clear()
            for f in sorted((self.home/'sessions').glob('*/session.db'),reverse=True):self.listing.addItem(f.parent.name)
            self.listing.addItems(['Пример v3.1','Final · угол, ход 292','Final · дверь, ход 225'])
            self.listing.blockSignals(False)
            self.open_history(0)
        else:
            self.last_key=None
            if i==0:
                self.current=None;self.canvas.f=None;self.canvas.update();self.roster.setRowCount(0)
                self.focus.setText('Выберите мышь');self.info.clear();self.team.setText('Отряд');self.outcome.clear()
                for field in self.nums:field.setText('—')
            self.refresh()
    def attach(self):
        self.last_key=None
        if self.replaying:self.tab(0)
        self.refresh()

    def open_history(self,i):
        if i<0:return
        self.selected=None;self.canvas.mode='team'
        self.playtimer.stop();self.playbutton.setText('Пуск')
        try:
            self.mark.setText('ПОВТОР  /  без сети');self.mark.setStyleSheet('color:#74e4cb;font-weight:600;')
            demo={'Пример v3.1':'sample','Final · угол, ход 292':'corner','Final · дверь, ход 225':'door'}.get(self.listing.currentText())
            if demo:
                self.folder=None
                with gzip.open(ROOT/'examples'/(demo+'.jsonl.gz')) as f:self.sample=[json.loads(line) for line in f]
                count=len(self.sample);idx=min(14,count)
                if demo!='sample':self.mark.setText('ПЛАН FINAL  /  без сети')
            else:
                self.folder=self.home/'sessions'/self.listing.currentText()
                db=readonly(self.folder/'session.db')
                try:count=db.execute('SELECT max(id) FROM frames').fetchone()[0] or 0
                finally:db.close()
                idx=max(1,count-30)
            self.slider.blockSignals(True)
            self.slider.setRange(1,max(1,count));self.slider.setValue(idx)
            self.slider.blockSignals(False)
            self.seek(idx)
        except Exception as e:self.notice(e)

    def toggle(self):
        if self.playtimer.isActive():
            self.playtimer.stop();self.playbutton.setText('Пуск')
        else:
            if self.slider.value()>=self.slider.maximum():self.slider.setValue(1)
            self.playtimer.start(100);self.playbutton.setText('Пауза')
    def shift(self,n):
        if self.slider.value()>=self.slider.maximum() and n>0:
            self.playtimer.stop();self.playbutton.setText('Пуск')
        else:self.slider.setValue(self.slider.value()+n)
    def seek(self,idx):
        if not self.replaying:return
        try:
            f=self.fetch(self.folder,idx) if self.folder else self.sample[idx-1]
            self.draw(f)
            self.counter.setText(f'{idx} / {self.slider.maximum()}')
            if self.playtimer.isActive():self.playtimer.setInterval(int(1000*f['metrics'].get('period',1.5)/float(self.mult.currentText()[:-1])))
        except Exception as e:self.notice(e)

    def fetch(self,folder,idx):
        db=readonly(folder/'session.db')
        try:w,f=replay(db,idx,read(folder/'session.json')['config'])
        finally:db.close()
        f.update(free=list(w.free),walls=list(w.walls),traps=list(w.traps.items()),
                 target=list(w.confirmed or w.guessed),confirmed=bool(w.confirmed))
        return f

    def draw(self,f):
        self.current=f
        a=f['a'];stats=f['stats'];own=entities(a)
        if self.selected not in own:
            self.selected=(max(own,key=lambda i:own[i]['hp']) if own and f['state']=='offline' else next(iter(own),None))
        cargo=sum(pocket(m,'coins') for m in own.values())
        values=[a['roundId'],a['turnNo'],stats.get('steps',0),f"{cargo} / {stats.get('delivered',0)}",
                sum(pocket(m,'cheese') for m in own.values()),
                ('≈' if stats.get('source')=='logs' else '')+str(stats['score']) if stats.get('score') is not None else '—',
                str(round(f['ms']))+' мс',f"{a['nextTurnIn']:.2f} с"]
        for x,y in zip(self.nums,values):x.setText(str(y))
        self.outcome.setText('Победы {}   •   гибели {}   •   отзыв {}   •   штраф {}   •   эвакуации {}   •   неизвестно {}   •   {}    /    *при получении кадра'.format(
            *(stats.get(k,0) for k in ('kills','death','recall','penalty','evac','unresolved')),
            'активность выполнена' if stats.get('active') else 'цель 501 шаг'))
        self.team.setText('Отряд   %d / %d     ·     %s'%(len(own),stats.get('roster',len(own)),f['profile']))
        data=[]
        for i,(mid,m) in enumerate(own.items()):
            task=f['decisions'].get(mid,{}).get('task','—')
            data.append([i+1,m['hp'],str(pocket(m,'coins'))+'/'+str(capacity(m)),pocket(m,'cheese'),
                         ''.join(l for k,l in [('boots','С'),('belt','П'),('armor','Б'),('cap','К')] if equip(m,k)) or '—',NAMES.get(task,task)])
        fill(self.roster,data)
        self.canvas.bind(f,self.selected)
        self.select(self.selected)
    def pick_row(self,i,j):
        if self.current and i<len(entities(self.current['a'])):self.select(list(entities(self.current['a']))[i])
    def select(self,mid):
        self.selected=mid;self.canvas.mid=mid
        self.canvas.fit(self.canvas.mode)
        if not self.current:return
        f=self.current;own=entities(f['a'])
        if mid not in own:
            self.focus.setText('Ожидание нового похода');self.info.clear();return
        idx=list(own).index(mid)
        self.roster.selectRow(idx)
        m=own[mid];d=f['decisions'].get(mid,{})
        face={'up':'↑','down':'↓','left':'←','right':'→'}.get(m.get('facing'),'')
        self.focus.setText(f"№ {idx+1}     {pos(m)}    {face}    •    {m['hp']} HP")
        msg=[d.get('why','Нет команды'),f"Защита {m.get('immunityTurns',0)}   •   Рывок через {m.get('dashCooldown','?')}",
             'Слоты  '+(', '.join(k for k in ('armor','cap','boots','belt') if equip(m,k)) or 'нет'),
             'Цель   '+str(d.get('goal','—'))+'    •    '+{'offline':'расчёт без отправки','waiting':'пауза без отправки','accepted':'принято','rejected':'отказ','skipped':'пропуск','empty':'нет отряда','unknown':'исход неизвестен'}.get(f['state'],f['state']),
             'План   '+str(len(travel(d.get('cmd',{}))))+' кл.    •    Исполнено ранее   '+str(max(0,len(f['actual'].get(mid,[]))-1))+' кл.']
        if 'review_turn' in d:msg.append('Пересмотр на ходу '+str(d['review_turn']))
        if d.get('inside'):msg.insert(0,'Стартовая комната • поиск двери')
        if d.get('stuck'):msg.append('Повтор маршрута • пересмотр ветви')
        if d.get('tour'):msg.append('Задача до хода '+str(d['tour'][1])+'  •  осталось '+str(d['tour'][2])+' кл.')
        if 'risk' in d:msg.append('Оценка снижения HP   %.2f%%'%(100*d['risk']))
        if self.replaying and self.folder is None and self.slider.value()<len(self.sample):
            after=self.sample[self.slider.value()]
            mv=next((x for x in after['a'].get('moves',[]) if x.get('mouseId')==mid),None)
            if mv:msg.append('Следующий кадр    %s из %s шагов   %s'%(mv.get('steps','?'),mv.get('requested','?'),mv.get('reason','')))
        for task,u,q in d.get('alternatives',[]):msg.append('Другой вариант   %s   %s   %s'%(NAMES.get(task,{'attack':'Атака','breakthrough':'Прорыв'}.get(task,task)),q,u))
        self.info.setPlainText('\n'.join(msg))
    def notice(self,exc):
        self.status.setText('Ошибка  •  '+str(exc)[:108])
    def refresh(self):
        try:self.update_session()
        except Exception as exc:self.notice(exc)
    def update_session(self):
        for proc in self.children_proc[:]:
            if proc.poll() is not None:
                self.children_proc.remove(proc)
                if proc.returncode:self.statusBar().showMessage('Ошибка процесса, код '+str(proc.returncode),15000)
                elif hasattr(proc,'destination'):
                    dest=read(proc.session_folder/'export.json',{}).get('path',proc.destination)
                    self.statusBar().showMessage('Экспорт   '+str(dest),30000)
        sid=read(self.home/'current.json')
        if not sid or Path(sid).name!=sid:
            self.status.setText('Нет запущенной сессии  •  Доступен автономный пример во вкладке «Повторы»')
            if not self.replaying:self.mark.setText('НЕТ СЕССИИ')
            if self.stack.currentIndex()==2:
                self.learn.setPlainText('Профиль A0   •   закреплён\n\nСопоставленных приказов в исходной выборке   '+str(model()['table'][''][0])+
                 '\n\nДля новых измерений запустите Training на тестовом сервере.\nПараметры Tournament остаются неизменными.')
            if self.stack.currentIndex()==3:self.diag.setPlainText('Рабочий каталог\n'+str(self.home)+'\n\nСессий пока нет.')
            return
        folder=self.home/'sessions'/sid
        self.live=folder
        s=read(folder/'session.json',{});status=read(folder/'status.json',{})
        hb=read(folder/'heartbeat.json',{})
        age=max(0,time.time()-hb.get('time',0))
        state=status.get('state','starting')
        out=read(folder/'export.json',{})
        if out and getattr(self,'last_export',None)!=out:
            self.last_export=out
            self.statusBar().showMessage(('Локальная копия • ' if out.get('fallback') else 'Результаты • ')+
                                         out.get('path',out.get('problem','')),30000)
        if state=='running' and time.time()-status.get('time',0)>10:state='нет связи'
        remaining=s.get('until')
        rest=' • осталось %.2f ч'%max(0,(remaining-time.time())/3600) if remaining else ''
        self.status.setText(f"{sid}  •  {state}{rest}  •  перезапуски {status.get('restarts',0)}  •  "+
            ('обновление %.1f с назад'%age if hb else 'ожидание данных')+('  •  старый кадр' if hb and age>5 else ''))
        if self.replaying:return
        self.mark.setText(s.get('mode','')+'  /  '+('ФИНАЛ' if s.get('server')=='final' else 'ТЕСТ'))
        self.mark.setStyleSheet('font-weight:600;color:'+ (C['red'] if s.get('server')=='final' else C['mint']))
        learn=read(folder/'learning.json',{})
        if not (folder/'session.db').is_file():return
        db=readonly(folder/'session.db')
        try:
            last=db.execute('SELECT max(id) FROM frames').fetchone()[0]
            if self.stack.currentIndex()==1:
                data=[]
                for rid,val in db.execute('SELECT rid,summary FROM rounds ORDER BY rowid DESC'):
                    q=json.loads(val)
                    data.append([rid,q['frames'],q.get('steps',0),'✓' if q.get('active') else '—',
                        q['score'] if q.get('score') is not None else '—',*[q.get(k,0) for k in ('kills','death','penalty','evac','gaps')]])
                fill(self.rounds,data)
                done=sum(row[3]=='✓' for row in data)
                self.status.setText(self.status.text()+f'  •  активность {done}/{len(data)}')
        finally:db.close()
        if self.stack.currentIndex()==2:
            text=['Профиль запуска    '+s['profile'],'Режим    '+s['mode'],
                  'Закреплённая версия    '+s['profile_hash'][:16],'',
                  'Обновление после раунда    '+learn.get('status','сбор отключён' if s['mode']=='Tournament' else 'ожидание границы раунда'),
                  'Действующий    '+learn.get('active',s['profile']),'Кандидат    '+learn.get('candidate','—'),
                  'Новых наблюдений    '+str(learn.get('new','—')),'Всего живых наблюдений Training    '+str(learn.get('experience','—')),'Резервная копия    '+learn.get('backup','—'),
                  '','Ошибки прогнозов и итоги раунда',json.dumps(learn.get('summary',{}),indent=2,ensure_ascii=False)]
            warn=read(folder/'learning-warning.json')
            if warn:text.insert(0,'Необходимо восстановление пропусков    '+str(warn))
            history=[]
            for item in (folder/'reviews').glob('*.json'):
                previous=read(item,{})
                if 'summary' not in previous:continue
                q=previous['summary']
                history.append((previous.get('rid',''),previous.get('new',0),q.get('before',{}).get('logloss'),
                              q.get('challenger',{}).get('logloss'),q.get('deaths',0),q.get('evac',0)))
            if history:
                text.extend(['','Раунд     •     получено     •     log loss базы / кандидата     •     гибели / сдачи'])
                for r,n,old,new,dead,evac in sorted(history)[-40:]:
                    text.append(f'{r}     •     {n}     •     {old} / {new}     •     {dead} / {evac}')
            self.learn.setPlainText('\n'.join(text))
        if last and (sid,last)!=self.last_key:
            self.last_live=self.fetch(folder,last);self.last_key=sid,last
            if self.stack.currentIndex()==0:self.draw(self.last_live)
        if self.stack.currentIndex()==3:
            latest=self.last_live or {}
            self.diag.setPlainText('Контроллер  /  '+sid+'\n\n'+json.dumps(dict(status=status,heartbeat=hb,
                export=read(folder/'export.json'),memory={k:latest.get('stats',{}).get(k) for k in
                ('area','restored','atlas','pockets','inside','outings')},notice=read(folder/'notice.json'),timing=latest.get('metrics'),state=latest.get('state'),
                reply=latest.get('reply'),profile=s.get('profile_hash')),indent=2,ensure_ascii=False))
    def launch(self):
        dialog=Start(self,self.home)
        if dialog.exec_()!=QDialog.Accepted:return
        mode=dialog.mode.currentText()
        server=['test','final'][dialog.server.currentIndex()]
        if mode=='Training' and server!='test':return
        if server=='final' and QMessageBox.question(self,'Финал','Начать реальное управление отрядом на финальном сервере?',
                                QMessageBox.Yes|QMessageBox.No,QMessageBox.No)!=QMessageBox.Yes:return
        args=[sys.executable,'-B',str(ROOT/'main.py'),'play','--mode',mode,'--server',server,
              '--profile',dialog.profiles.currentText(),'--pipe']
        if mode=='Training':args+=['--hours',str(dialog.hours.value())]
        try:
            token=dialog.token.text().strip()
            if not token.isascii() or any(not 33<=ord(c)<=126 for c in token):
                raise ValueError('Некорректный токен')
            p=self.spawn(args,True)
            p.stdin.write(token.encode('ascii')+b'\n')
            p.stdin.close()
            self.tab(0)
        except Exception as exc:self.notice(exc)
        finally:dialog.token.clear()
    def spawn(self,args,pipe=False):
        p=subprocess.Popen(args,stdin=subprocess.PIPE if pipe else subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,cwd=ROOT,
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0)|getattr(subprocess,'CREATE_NEW_PROCESS_GROUP',0),
            start_new_session=(os.name!='nt'))
        self.children_proc.append(p)
        return p
    def stop(self):
        if not self.live:return
        d=QMessageBox(self)
        d.setWindowTitle('Управление сессией')
        d.setText('Остановить управление? Сервер продолжит раунд.')
        immediate=d.addButton('Сейчас',QMessageBox.DestructiveRole)
        late=d.addButton('После раунда',QMessageBox.AcceptRole)
        d.addButton(QMessageBox.Cancel);d.exec_()
        if d.clickedButton() in (immediate,late):
            try:(self.live/('stop' if d.clickedButton()==immediate else 'finish')).touch()
            except Exception as e:self.notice(e)
    def open_results(self):
        try:
            from PyQt5.QtCore import QUrl
            from PyQt5.QtGui import QDesktopServices
            folder=self.folder if self.replaying else self.live
            dest=desktop()/'DatsEscape'
            if folder:
                path=read(folder/'export.json',{}).get('path')
                if path and Path(path).parent.is_dir():dest=Path(path).parent
            dest.mkdir(parents=True,exist_ok=True)
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(dest)))
        except Exception as exc:self.notice(exc)
    def save_image(self):
        path,_=QFileDialog.getSaveFileName(self,'Сохранить кадр','frame.png','PNG (*.png)')
        if path:self.grab().save(path)
    def export(self):
        f=self.folder if self.replaying else self.live
        if not f:return
        out=location(f,self.home)
        try:
            p=self.spawn([sys.executable,'-B',str(ROOT/'tools.py'),'export','--session',f.name])
            p.destination=out;p.session_folder=f
            self.statusBar().showMessage('Подготовка ZIP во внешнем процессе…')
        except Exception as e:self.notice(e)

def run():
    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling,True)
    app=QApplication(sys.argv)
    win=Window();win.show()
    return app.exec_()

if __name__=='__main__':sys.exit(run())

