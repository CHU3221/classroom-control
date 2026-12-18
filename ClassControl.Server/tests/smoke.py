"""Deterministic clock and HTTP contract tests of actual app.py. No production files."""
import sys, os, json, tempfile, threading
from pathlib import Path
from datetime import datetime, timezone, timedelta
from concurrent.futures import ThreadPoolExecutor
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from common import Client

def category(k, proc, web):
    return {"id":k,"name":k,"enabled":True,"process_blocklist":proc,"web_blocklist":web}

def event(k,day,a,b,c,g):
    return {"id":k,"name":k,"day":day,"start_minute":a,"end_minute":b,"category_ids":c,"group_ids":g}

def run():
    with tempfile.TemporaryDirectory() as data:
        os.environ.update(DATA_DIR=data,ADMIN_ENV_FILE="",ADMIN_USER="admin",ADMIN_PASSWORD="x",CLIENT_TOKEN="legacy-fixture",COOKIE_SECURE="0")
        import app
        # Migration from RC1 active global schedule and old manual restriction.
        old={"schema_version":2,"timezone":"Asia/Seoul","automatic_enabled":True,
             "categories":[category("game",["game.exe"],["game.example.com"])],
             "profiles":[{"id":"old-profile","name":"기존 수업","category_ids":["game"]}],
             "weekly_schedule":[{"day":4,"start_minute":840,"end_minute":960,"profile_id":"old-profile"}],
             "override":{"profile_id":"old-profile","starts_at":"2026-12-18T04:00:00Z","expires_at":"2026-12-18T08:00:00Z"}}
        directory=Path(data)
        (directory/"manager.json").write_text(json.dumps(old))
        (directory/"server.json").write_text(json.dumps({"schema_version":1,"client_token":"legacy-fixture","public_url":"https://classcontrol.example.com"}))
        clock=[datetime(2026,12,18,4,59,59,tzinfo=timezone.utc)] # Friday 13:59:59 KST
        app.now_utc=lambda:clock[0]
        app.initialize()
        assert app.manager["schema_version"]==3 and not app.manager["automatic_enabled"]
        assert app.manager["weekly_schedule"][0]["group_ids"]==[]
        assert app.manager["allow_override"] is None
        assert json.loads((directory/"manager.v2.backup.json").read_text())==old
        assert app.server_config["legacy_token"]=="legacy-fixture" and app.server_config["groups"]==[]
        class Local:
            pass
        loc=Local();server=app.ThreadingHTTPServer(("127.0.0.1",0),app.Handler);loc.base="http://127.0.0.1:"+str(server.server_port)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        try:
            admin=Client(loc);agent=Client(loc);admin.login(password="x")
            def snapshot():return admin.snapshot()
            def settings(m,expected=200,base=None,confirm=False):
                j=snapshot()
                return admin.req("/api/admin/settings",{"base_revision":base or j["settings_revision"],"settings":m,"confirm_enable":confirm},expected)
            def action(name,expected=200,**kwargs):
                return admin.req("/api/admin/control",{"action":name,"base_revision":snapshot()["settings_revision"],**kwargs},expected)
            def group(name):
                j=admin.req("/api/admin/server",{"action":"group_add","name":name,"base_revision":snapshot()["server"]["revision"]})
                gid=next(g["id"] for g in j["server"]["groups"] if g["name"]==name)
                token=admin.req("/api/admin/token/reveal",{"group_id":gid,"password":"x"})["client_token"]
                return gid,token
            ga,ta=group("class1");gb,tb=group("class2")
            p=lambda token:agent.req("/policy.json",token=token)
            legacy=p("legacy-fixture")
            assert not legacy["enabled"] and legacy["starts_at"] is None and legacy["expires_at"] is None
            assert set(legacy)=={"schema_version","enabled","starts_at","expires_at","process_blocklist","web_blocklist","revision"}
            assert legacy["schema_version"]==1 and len(legacy["revision"])==64
            agent.req("/policy.json",expected=401,token="wrong")
            # Alias is for display, not the group identity. Same MAC namespace is token-scoped.
            aa=agent.req("/api/v1/register",{"alias":"class2","mac":"02:00:00:00:00:01"},token=ta)
            assert aa=={"client_id":"020000000001","ttl_sec":60,"heartbeat_interval_sec":15,"policy_revision":legacy["revision"]}
            agent.req("/api/v1/heartbeat",{"client_id":aa["client_id"],"policy_revision":None},expected=404,token=tb)
            bb=agent.req("/api/v1/register",{"alias":"same-PC","mac":"020000000001"},token=tb)
            assert bb==aa
            assert {c["group_id"] for c in snapshot()["clients"]}=={ga,gb}
            j=snapshot();m=j["settings"]
            m["categories"] += [category("ai",["game.exe","ai.exe"],["ai.example.com"]),category("video",["video.exe"],["video.example.com"])]
            m["weekly_schedule"] += [event("a1",4,840,960,["game"],[ga]),event("a2",4,900,1020,["ai"],[ga]),
                                     event("b",4,840,1020,["video"],[gb]),event("unassigned",4,840,1020,["ai"],[])]
            m["allow_presets"].append({"id":"partial","name":"AI 허용","duration_min":15,"all_categories":False,"category_ids":["ai"]})
            m["automatic_enabled"]=True
            settings(m,400) # explicit enable confirmation
            j=settings(m,confirm=True)
            assert not p(ta)["enabled"] and not p(tb)["enabled"]
            assert j["group_states"][0]["next_restriction_at"]=="2026-12-18T05:00:00Z"
            clock[0]+=timedelta(seconds=1)
            pa,pb=p(ta),p(tb)
            assert pa["enabled"] and pa["process_blocklist"]==["game.exe"] and pa["expires_at"]=="2026-12-18T06:00:00Z"
            assert pb["process_blocklist"]==["video.exe"] and not p("legacy-fixture")["enabled"]
            clock[0]+=timedelta(hours=1)
            pa=p(ta)
            assert pa["process_blocklist"]==["ai.exe","game.exe"] and pa["web_blocklist"]==["ai.example.com","game.example.com"]
            assert pa["starts_at"]=="2026-12-18T06:00:00Z" and pa["expires_at"]=="2026-12-18T07:00:00Z"
            assert agent.req("/api/v1/heartbeat",{"client_id":aa["client_id"],"policy_revision":None},token=ta)["policy_revision"]==pa["revision"]
            agent.req("/api/v1/heartbeat",{"client_id":aa["client_id"],"policy_revision":pa["revision"]},token=ta)
            assert next(c for c in snapshot()["clients"] if c["group_id"]==ga)["synced"]
            # Many interleaved GETs, including independent connection per Agent request.
            with ThreadPoolExecutor(max_workers=6) as pool:
                queries=[ta,tb,"legacy-fixture"]*6
                got=list(pool.map(lambda tok:Client(loc).req("/policy.json",token=tok),queries))
                assert all(q["process_blocklist"]==({"legacy-fixture":[],ta:["ai.exe","game.exe"],tb:["video.exe"]}[tok]) for tok,q in zip(queries,got))
            action("manual",400)
            action("allow_start",preset_id="partial",group_ids=[ga])
            assert p(ta)["process_blocklist"]==["game.exe"] and p(tb)["process_blocklist"]==["video.exe"]
            assert p(ta)["expires_at"]=="2026-12-18T06:15:00Z"
            action("allow_start",409,preset_id="break-10",group_ids=[gb])
            clock[0]+=timedelta(minutes=15)
            assert p(ta)["process_blocklist"]==["ai.exe","game.exe"]
            action("allow_start",preset_id="break-20",group_ids=[ga])
            assert not p(ta)["enabled"] and p(tb)["enabled"]
            # Restart on same persisted snapshot during break.
            app.initialize()
            assert not p(ta)["enabled"] and p(tb)["enabled"]
            clock[0]+=timedelta(minutes=20)
            assert p(ta)["enabled"]
            # Bound at next schedule transition. After A1 ends, the overlapping A2 remains.
            clock[0]=datetime(2026,12,18,7,0,tzinfo=timezone.utc)
            assert p(ta)["web_blocklist"]==["ai.example.com"] and p(ta)["expires_at"]=="2026-12-18T08:00:00Z"
            # Revision does not depend on labels/metadata.
            oldp=p(ta);j=snapshot();m=j["settings"];m["weekly_schedule"][-1]["name"]="renamed"
            rev=j["settings_revision"];settings(m)
            assert p(ta)==oldp
            settings(m,409,base=rev)
            # Overlap of categories whose individual lists are <=500 is still rejected when union >500.
            j=snapshot();bad=j["settings"];bad["categories"] += [category("bulk1",[f"a{i}.exe" for i in range(300)],[]),category("bulk2",[f"b{i}.exe" for i in range(300)],[])]
            bad["weekly_schedule"] += [event("bulk1",0,60,120,["bulk1"],[ga]),event("bulk2",0,90,130,["bulk2"],[ga])]
            settings(bad,400)
            assert p(ta)==oldp # rejected write no effect
            # Existing protections and 1-minute granularity.
            j=snapshot();bad=j["settings"];bad["categories"][0]["process_blocklist"]=["explorer.exe"];settings(bad,400)
            j=snapshot();bad=j["settings"];bad["categories"][0]["web_blocklist"]=["classcontrol.example.com"];settings(bad,400)
            j=snapshot();m=j["settings"];m["weekly_schedule"].append(event("midnight",6,1439,1440,["game"],[ga]))
            settings(m)
            clock[0]=datetime(2026,12,20,14,59,tzinfo=timezone.utc)
            assert p(ta)["enabled"];clock[0]+=timedelta(minutes=1);assert not p(ta)["enabled"]
            clock[0]=datetime(2026,12,25,6,0,tzinfo=timezone.utc)
            assert p(ta)["enabled"] and p(ta)["revision"]!=oldp["revision"]
            action("allow_start",preset_id="break-10",group_ids=[ga,gb]);assert not p(ta)["enabled"] and not p(tb)["enabled"]
            action("stop")
            assert not p(ta)["enabled"] and not p(tb)["enabled"] and not snapshot()["settings"]["automatic_enabled"]
            assert snapshot()["settings"]["allow_override"] is not None # break survives stop
            app.initialize();assert not p(ta)["enabled"] and not p(tb)["enabled"]
            # Even repeated stop while already OPEN invalidates a previously captured enable request.
            j=snapshot(); stale=j["settings"];stale["automatic_enabled"]=True;stale_rev=j["settings_revision"]
            action("stop");settings(stale,409,base=stale_rev,confirm=True)
            # Re-enable requires confirmation; current break still holds until expiry.
            j=snapshot();m=j["settings"];m["automatic_enabled"]=True;settings(m,confirm=True);assert not p(ta)["enabled"]
            action("allow_end",400,confirm=False);assert not p(ta)["enabled"]
            action("allow_end",confirm=True);assert p(ta)["enabled"]
            with app.LOCK:app.clients[(ga,aa["client_id"])]["seen"]-=61
            agent.req("/api/v1/heartbeat",{"client_id":aa["client_id"],"policy_revision":None},expected=404,token=ta)
            agent.req("/api/v1/heartbeat",{"client_id":bb["client_id"],"policy_revision":None},token=tb)
            assert agent.req("/api/v1/register",{"alias":"PC","mac":"020000000001"},token=ta)["client_id"]==aa["client_id"]
            assert json.loads((directory/"policy.json").read_text())["enabled"] is False
            print("PASS: schema-2 migration OPEN/unassigned, contract, concurrent group isolation, duplicate MAC scoped, union/partial/full overlay, expiry, restart, global stop, revisions, TTL and protections")
        finally:
            server.shutdown();server.server_close();thread.join()

if __name__=="__main__":run()
