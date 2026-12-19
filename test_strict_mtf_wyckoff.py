import os,tempfile,sys
os.environ.update(DB_PATH=os.path.join(tempfile.mkdtemp(),"test.db"),PAPER_START_BALANCE="1000")
sys.path.insert(0,os.getcwd())
import app
base=[{"time":i*900,"open":105,"high":110,"low":100,"close":105,"volume":100} for i in range(24)]
def c(t,o,h,l,cl,v=100): return {"time":t*900,"open":o,"high":h,"low":l,"close":cl,"volume":v}
# Event can be anywhere in the expanded last-eight-closed-candle window.
spring=base+[c(24,105,109,98,101,150)]+[c(25+i,101,106,100,102) for i in range(7)]
ok,msg=app.wyckoff_confirm(spring,"LONG"); assert ok,msg
breakout=base+[c(24,105,112,104,111,150)]+[c(25+i,111,111,109,110) for i in range(7)]
ok,msg=app.wyckoff_confirm(breakout,"LONG"); assert not ok,msg
stale=base+[c(24,105,109,98,101,150)]+[c(25+i,114,116,113,115) for i in range(7)]
ok,msg=app.wyckoff_confirm(stale,"LONG"); assert not ok,msg
novol=base+[c(24,105,109,98,101,99)]+[c(25+i,101,106,100,102) for i in range(7)]
ok,msg=app.wyckoff_confirm(novol,"LONG"); assert not ok,msg
exactvol=base+[c(24,105,109,98,101,100)]+[c(25+i,101,106,100,102) for i in range(7)]
ok,msg=app.wyckoff_confirm(exactvol,"LONG"); assert ok,msg  # >= 1.00x baseline volume is accepted
upthrust=base+[c(24,105,112,101,109,150)]+[c(25+i,109,110,104,108) for i in range(7)]
ok,msg=app.wyckoff_confirm(upthrust,"SHORT"); assert ok,msg
print("PASS expanded 8-candle Spring/Upthrust window, recency, and event-candle volume tests")
