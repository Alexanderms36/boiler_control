"""Run with python -m unittest discover -s tests -v. No boiler, serial port or network required."""
import asyncio
from contextlib import asynccontextmanager
import csv
from io import StringIO
import json
import tempfile
from pathlib import Path
import unittest

import httpx
from config import Settings
from main import create_app, Command
from rules.controller import Controller
from rules.devices import DeviceError, Demo
from rules.otgateway import OTGateway
from rules.nevoton import Nevoton

URL = "http://127.0.0.1:8000"


def cfg(adapter="demo", **kwargs):
    return Settings(adapter=adapter, db=":memory:", **kwargs)


@asynccontextmanager
async def web(settings, factory=None):
    app = create_app(settings, factory) if factory else create_app(settings)
    async with app.router.lifespan_context(app):
        ctrl = app.state.controller
        if ctrl.device:
            for _ in range(120):
                if ctrl.last:
                    break
                await asyncio.sleep(.005)
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=URL) as browser:
            yield browser, ctrl


def cmd(c, value):
    return Command(value=value, epoch=c.epoch, version=c.version)


def auth(c):
    return {"Origin":URL, "X-Kontur":c.token}


class WebTests(unittest.IsolatedAsyncioTestCase):
    async def test_unconfigured_and_routes(self):
        async with web(cfg("none")) as (b,c):
            for route in ["/", "/static/style.css", "/static/app.js", "/docs", "/openapi.json", "/report",
                          "/swagger/swagger-ui-bundle.js", "/swagger/swagger-ui.css"]:
                self.assertEqual((await b.get(route)).status_code, 200)
            s = (await b.get("/api/status")).json()
            self.assertEqual(s["connection"], "not_configured")
            self.assertIsNone(s["supply_temperature"])
            self.assertIsNone(s["setpoint"])
            self.assertIsNone(s["flow_temperature_c"])
            self.assertIsNone(s["target_temperature_c"])
            self.assertFalse(s["can_write"])
            self.assertEqual((await b.get("/main.py")).status_code,404)

    async def test_demo_cycle_and_export(self):
        async with web(cfg()) as (b,c):
            raw = cmd(c,49).model_dump()
            r = await b.post("/api/setpoint",json=raw,headers=auth(c))
            self.assertEqual(r.status_code, 200)
            s = r.json()
            self.assertEqual(s["setpoint"], 49)
            self.assertEqual(s["target_temperature_c"], 49)
            self.assertEqual(s["flow_temperature_c"], s["supply_temperature"])
            self.assertEqual((await b.post("/api/setpoint",json=raw,headers=auth(c))).status_code,409)
            await b.post("/api/demo",json={"paused":True},headers=auth(c))
            s = (await b.get("/api/status?panel=true")).json()
            self.assertEqual(s["connection"],"ot")
            self.assertIsNone(s["burner_on"])
            self.assertIsNone(s["supply_temperature"])
            self.assertIsNone(s["history"][-1][1])
            self.assertIn("temp", s["last"])
            self.assertEqual((await b.post("/api/setpoint",json=cmd(c,51).model_dump(),headers=auth(c))).status_code,409)
            await b.post("/api/demo",json={"paused":False},headers=auth(c))
            self.assertEqual((await b.get("/api/status")).json()["connection"],"online")
            for kind in ("events","parameters","readings"):
                r = await b.get("/api/export/"+kind+".csv")
                rows = list(csv.reader(StringIO(r.text), delimiter=";"))
                self.assertGreater(len(rows),2)
                self.assertTrue(all(len(row)==len(rows[0]) for row in rows))
            report = (await b.get("/report")).text
            self.assertEqual(report.count("<section>"),3)
            self.assertIn("стороне модели — 1",report)
            self.assertIn("возвратов после потери данных — 1",report)

    async def test_request_validation_and_origin(self):
        async with web(cfg()) as (b,c):
            url="/api/setpoint"
            valid=cmd(c,52).model_dump()
            for v in [True,None,49.5,"50",-1,81]:
                self.assertEqual((await b.post(url,json={**valid,"value":v},headers=auth(c))).status_code,422)
            for hdr in [{"Origin":"http://other.invalid"},{"X-Kontur":"wrong"},{"Host":"other.invalid"},{"X-Forwarded-For":"127.0.0.1"}]:
                self.assertEqual((await b.post(url,json=valid,headers={**auth(c),**hdr})).status_code,403)
            self.assertEqual(c.last["target"],50)

    async def test_remote_lan_observation_only(self):
        app=create_app(cfg(lan="192.168.10.11"))
        async with app.router.lifespan_context(app):
            address="http://192.168.10.11:8000"
            transport=httpx.ASGITransport(app=app,client=("192.168.10.99",31234))
            async with httpx.AsyncClient(transport=transport,base_url=address) as b:
                r=await b.get("/api/status?panel=true")
                self.assertIsNone(r.json()["csrf"])
                self.assertFalse(r.json()["can_write"])
                self.assertEqual((await b.post("/api/demo",headers={"Origin":address},json={"paused":True})).status_code,403)
                self.assertEqual((await b.get("/api/status",headers={"Host":"localhost"})).status_code,403)

    async def test_events_persist(self):
        with tempfile.TemporaryDirectory() as path:
            s=Settings(adapter="demo",db=str(Path(path)/"events.db"))
            async with web(s) as (_,c):
                await c.command(cmd(c,52))
            import sqlite3
            db=sqlite3.connect(s.db)
            self.assertEqual(db.execute("SELECT COUNT(*) FROM events WHERE kind='command'").fetchone()[0],1)
            db.close()

    async def test_race_and_stale(self):
        async with web(cfg()) as (_,c):
            request=cmd(c,49)
            results=await asyncio.gather(c.command(request),c.command(request),return_exceptions=True)
            self.assertEqual(sum(r is None for r in results),1)
            c.seen -= 7
            self.assertEqual(c.snapshot()["connection"],"stale")
            self.assertFalse(c.snapshot()["can_write"])

    def test_profile_checks(self):
        self.assertEqual(Settings.from_env({}).mode,"none")
        for options in [dict(adapter="invalid"),dict(adapter="otgateway",ip="8.8.8.8",user="u",password="p"),
                        dict(adapter="demo",control=True),dict(adapter="nevoton",port="COM3",address=0)]:
            with self.assertRaises(ValueError):
                Settings(**options)
        with self.assertRaises(ValueError):
            Settings.from_env({"BOILER_WRITE":"YES","BOILER_ADAPTER":"nevoton","RTU_PORT":"COM3"})


class RestEmulator:
    def __init__(self):
        self.writes=[]
        self.refuse=False
        self.fail=False
        self.lost_reply=False
        self.data={
            "settings/system":{"unit_system":0},
            "sensor?id=2":{"type":1,"purpose":2,"enabled":True},
            "sensor?id=8":{"type":9,"purpose":252,"enabled":True},
            "sensors?detailed=1":[{}, {}, {"connected":True,"value":47.3,"purpose":2}, {}, {}, {}, {}, {},
                                   {"connected":True,"value":1.6,"purpose":252}],
            "settings/opentherm":{"options":{"native_otc":False}},
            "settings/pid":{"enabled":False}, "settings/equitherm":{"enabled":False},
            "settings/heating":{"enabled":True,"target":50,"min_temp":30,"max_temp":75},
            "vars":{"master":{"uptime":101,"emergency":{"state":False},"heating":{
                "enabled":True,"smart_control":False,"freezing":False,"overheat":False,
                "target_temp":50,"min_temp":30,"max_temp":75},"dhw":{"enabled":False,"overheat":False}},
                "slave":{"connected":True,"flame":True,"heating":{"active":True,"min_temp":30,"max_temp":70},
                         "dhw":{"active":False},"diag":{"active":False,"code":0},"fault":{"active":False,"code":0}}}
        }

    def __call__(self,req):
        if self.fail:
            raise httpx.ConnectError("unavailable")
        key=req.url.raw_path.decode().removeprefix("/api/")
        if req.method=="POST":
            self.writes.append((key,json.loads(req.content)))
            if not self.refuse:
                value=self.writes[-1][1]["target"]
                self.data["settings/heating"]["target"]=value
                self.data["vars"]["master"]["heating"]["target_temp"]=value
            if self.lost_reply:
                raise httpx.ReadTimeout("test")
        return httpx.Response(200,json=self.data.get(key,{}))


class RestTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.fake=RestEmulator()
        self.s=cfg("otgateway",ip="192.168.1.13",user="u",password="secret-only",control=True,low=40,high=58)
        self.g=OTGateway(self.s,httpx.MockTransport(self.fake))
        self.c=Controller(self.s,self.g)
        await self.c.refresh()
        self.assertIsNone(self.c.issue)
        self.addCleanup(self.c.store.db.close)
        self.addAsyncCleanup(self.g.close)

    async def test_rest_roundtrip(self):
        self.assertEqual(self.c.last["temp"],47.3)
        self.assertEqual(self.c.last["pressure"],1.6)
        self.assertNotIn("secret-only",str(self.c.snapshot(panel=True)))
        await self.c.command(cmd(self.c,51))
        self.assertEqual(self.fake.writes,[("settings/heating",{"target":51})])
        self.assertEqual(self.c.last["target"],51)
        self.assertFalse(self.c.snapshot()["can_write"])

    async def test_lost_reply_is_not_replayed(self):
        self.fake.lost_reply=True
        with self.assertRaises(DeviceError):
            await self.c.command(cmd(self.c,51))
        await self.c.refresh()
        self.assertEqual(self.c.last["target"],51)
        self.assertTrue(self.c.uncertain)
        with self.assertRaises(DeviceError):
            await self.c.command(cmd(self.c,52))
        self.assertEqual(len(self.fake.writes),1)

    async def test_http_success_without_change(self):
        self.fake.refuse=True
        with self.assertRaises(DeviceError):
            await self.c.command(cmd(self.c,51))
        self.assertTrue(self.c.uncertain)
        self.assertEqual(self.c.last["target"],50)

    async def test_preflight_guards(self):
        for v in (40,54,60,50):
            with self.assertRaises(DeviceError):
                await self.c.command(cmd(self.c,v))
        for d,k,v in [(self.fake.data["settings/pid"],"enabled",True),
                      (self.fake.data["vars"]["slave"]["fault"],"active",True),
                      (self.fake.data["vars"]["master"]["heating"],"smart_control",True),
                      (self.fake.data["vars"]["slave"]["dhw"],"active",True),
                      (self.fake.data["settings/system"],"unit_system",1),
                      (self.fake.data["sensors?detailed=1"][2],"connected",False)]:
            save=d[k]
            d[k]=v
            with self.assertRaises(DeviceError):
                await self.c.command(cmd(self.c,51))
            d[k]=save
            await self.c.refresh()
        self.assertEqual(self.fake.writes,[])

    async def test_lost_ot_and_wifi(self):
        self.fake.data["vars"]["slave"]["connected"]=False
        await self.c.refresh()
        self.assertEqual(self.c.issue["code"],"ot")
        self.fake.fail=True
        await self.c.refresh()
        self.assertEqual(self.c.issue["code"],"network")
        self.fake.fail=False
        self.fake.data["vars"]["slave"]["connected"]=True
        self.g.tick-=7
        await self.c.refresh()
        self.assertEqual(self.c.issue["code"],"frozen")
        self.fake.data["vars"]["master"]["uptime"]+=1
        await self.c.refresh()
        self.assertIsNone(self.c.issue)

    async def test_monitor_does_not_send_commands(self):
        s=cfg("otgateway",ip="192.168.1.2",user="u",password="p")
        async with web(s,lambda config: OTGateway(config,httpx.MockTransport(self.fake))) as (b,c):
            for path,payload in [("demo",{"paused":True}),("setpoint",cmd(c,51).model_dump())]:
                r=await b.post("/api/"+path,json=payload,headers=auth(c))
                self.assertEqual(r.status_code,409)
        self.assertFalse(self.fake.writes)


class SerialEmulator:
    connected=True
    def __init__(self):
        self.writes=[]
        self.holding={203:50,207:0,212:1,214:30,215:75}
        self.inputs={205:0x10A,207:47,209:0,210:15,211:928,214:75,215:35,216:40,217:0,219:0}
        self.truncate=False

    def close(self):
        self.connected=False

    async def connect(self):
        self.connected=True
        return True

    def reply(self,addr,values):
        from types import SimpleNamespace
        return SimpleNamespace(address=addr,registers=values,isError=lambda:False)

    async def read_holding_registers(self,addr,*,count,device_id):
        assert device_id==11
        return self.reply(addr,[self.holding.get(i,0) for i in range(addr,addr+count)])

    async def read_input_registers(self,addr,*,count,device_id):
        return self.reply(addr,[self.inputs.get(i,0) for i in range(addr,addr+count-int(self.truncate))])

    async def write_register(self,addr,value,*,device_id):
        self.writes.append((device_id,addr,value))
        self.holding[addr]=value
        return self.reply(addr,[value])


class RtuTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.serial=SerialEmulator()
        s=cfg("nevoton",port="COM3",control=True,low=35,high=60)
        self.c=Controller(s,Nevoton(s,self.serial))
        self.addCleanup(self.c.store.db.close)
        await self.c.refresh()

    async def test_registers_and_write(self):
        self.assertAlmostEqual(self.c.last["outside"],-7.2)
        self.assertEqual(self.c.last["pressure"],1.5)
        self.assertTrue(self.c.last["flame"])
        self.assertEqual(self.c.last["modulation"],0)
        self.assertIsNone(self.c.last["dhw_temp"])
        await self.c.command(cmd(self.c,51))
        self.assertEqual(self.serial.writes,[(11,203,51)])
        self.assertEqual(self.c.last["target"],51)

    async def test_rtu_short_frame_and_reconnect(self):
        self.serial.truncate=True
        await self.c.refresh()
        self.assertEqual(self.c.issue["code"],"rtu")
        self.serial.truncate=False
        self.serial.inputs[217]=1
        await self.c.refresh()
        self.assertEqual(self.c.issue["code"],"ot")
        self.serial.inputs[217]=0
        await self.c.refresh()
        self.assertIsNone(self.c.issue)

    async def test_room_mode_and_fault_block_write(self):
        self.serial.holding[207]=1
        with self.assertRaises(DeviceError):
            await self.c.command(cmd(self.c,51))
        self.assertIsNone(self.c.last["target"])
        self.serial.holding[207]=0
        self.serial.inputs[205]|=1
        await self.c.refresh()
        with self.assertRaises(DeviceError):
            await self.c.command(cmd(self.c,51))
        self.assertFalse(self.serial.writes)


if __name__=="__main__":
    unittest.main()
