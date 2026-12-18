"""Fresh-process integration, credential/deployment regression, and recovery."""
import io,json,os,subprocess,sys,tempfile,zipfile
from pathlib import Path
from common import Instance,pe,pair,OLD,OLD_PASSWORD,ROOT

def read_token(admin,gid,password):
    return admin.req("/api/admin/token/reveal",{"group_id":gid,"password":password})["client_token"]

def create_group(admin,name,password):
    j=admin.req("/api/admin/server",{"action":"group_add","name":name,"base_revision":admin.snapshot()["server"]["revision"]})
    gid=next(g["id"] for g in j["server"]["groups"] if g["name"]==name)
    return gid,read_token(admin,gid,password)

def action(admin,action,expected=200,**kw):
    return admin.req("/api/admin/server",{"action":action,"base_revision":admin.snapshot()["server"]["revision"],**kw},expected)

def main():
    with tempfile.TemporaryDirectory() as data:
        server=Instance(data)
        path=Path(data)
        # v0.1 migration preserves original categories, never activates.
        old={"schema_version":1,"presets":{"1":{"name":"수업","process_blocklist":["Chrome.exe"],"web_blocklist":["example.com"]},"2":{"name":"수업2","process_blocklist":[],"web_blocklist":[]}},"global":{"preset":1,"starts_at":"2026-12-01T00:00:00Z","expires_at":"2026-12-31T00:00:00Z"}}
        (path/"manager.json").write_text(json.dumps(old))
        try:
            server.start()
            a,b,c=server.client(),server.client(),server.client()
            auth=json.loads((path/"auth.json").read_text())
            assert auth["source"]=="managed" and auth["password"]["algorithm"]=="pbkdf2-sha256" and auth["password"]["iterations"]>=600_000
            assert OLD_PASSWORD not in json.dumps(auth)
            assert all((path/f).stat().st_mode&0o777==0o600 for f in ("auth.json","server.json","manager.json"))
            assert (path/"manager.v1.backup.json").is_file()
            assert not c.req("/policy.json",token=OLD)["enabled"]
            c.req("/api/admin/settings",expected=401)
            c.req("/api/admin/token/reveal",{"password":OLD_PASSWORD},401)
            c.req("/api/admin/server",{},401)
            c.req("/api/admin/account",{},401)
            c.req("/api/admin/deployment/upload",b"junk",401,binary=True)
            a.login();b.login();first=a.snapshot()
            assert first["settings"]["schema_version"]==3 and len(first["settings"]["categories"])==2 and not first["settings"]["automatic_enabled"]
            g1,t1=create_group(a,"class1",OLD_PASSWORD)
            g2,t2=create_group(a,"class2",OLD_PASSWORD)
            assert t1!=t2 and len(t1)==len(t2)==64
            assert t1 not in json.dumps(a.snapshot()) and t2 not in json.dumps(a.snapshot()) and OLD not in json.dumps(a.snapshot())
            a.req("/api/admin/server",{"action":"group_add","name":"x","base_revision":a.snapshot()["server"]["revision"]},403,csrf="")
            a.req("/api/admin/server",{"action":"url","public_url":"https://new.example.com","base_revision":first["server"]["revision"]},409)
            action(a,"group_add",400,name="CLASS1")
            for url in ("http://example.com","https://user:pwd@example.com","https://example.com/path","https://example.com?x=1","https://example.com:0","https://example.com\\bad"):
                action(a,"url",400,public_url=url)
            action(a,"url",200,public_url="https://new.example.com/")
            assert a.snapshot()["server"]["public_url"]=="https://new.example.com"
            a.req("/api/admin/token/reveal",{"group_id":g1,"password":"bad"},403)
            a.req("/api/admin/token/reveal",{"group_id":g1,"password":OLD_PASSWORD},403,csrf="")
            assert read_token(a,g1,OLD_PASSWORD)==t1
            reg={"alias":"same alias","mac":"020000000001"}
            c.req("/api/v1/register",reg,token=t1)
            c.req("/api/v1/register",reg,token=t2)
            c.req("/api/v1/register",reg,token=OLD)
            assert len(a.snapshot()["clients"])==3
            action(a,"group_rotate",400,group_id=g1,password=OLD_PASSWORD,confirm=False)
            action(a,"group_rotate",200,group_id=g1,password=OLD_PASSWORD,confirm=True)
            t1new=read_token(a,g1,OLD_PASSWORD);assert t1new!=t1 and t1new!=t2
            for endpoint,body in [("/policy.json",None),("/api/v1/register",reg),("/api/v1/heartbeat",{"client_id":reg["mac"],"policy_revision":None})]:
                c.req(endpoint,body,401,token=t1)
            c.req("/api/v1/heartbeat",{"client_id":reg["mac"],"policy_revision":None},404,token=t1new)
            c.req("/api/v1/heartbeat",{"client_id":reg["mac"],"policy_revision":None},token=t2)
            assert len(a.snapshot()["clients"])==2
            c.req("/api/v1/register",reg,token=t1new)
            # Deployment group selection mandatory. Reject no token/data leakage.
            a.req("/api/admin/deployment/download",expected=400)
            a.req("/api/admin/deployment/download?group_id="+g1,expected=404)
            c.req("/api/admin/deployment/download?group_id="+g1,expected=401)
            agent,manager=pe(b"agent"),pe(b"manager")
            a.req("/api/admin/deployment/upload",pair(agent,manager),403,csrf="",binary=True)
            a.req("/api/admin/deployment/upload",pair(agent,b"bad"),400,binary=True)
            a.req("/api/admin/deployment/upload",pair(agent,manager),binary=True)
            a.req("/api/admin/deployment/upload",pair(agent,b"bad"),400,binary=True)
            for gid,tok in ((g1,t1new),(g2,t2)):
                blob=a.req("/api/admin/deployment/download?group_id="+gid,download=True)
                with zipfile.ZipFile(io.BytesIO(blob)) as z:
                    assert set(z.namelist())=={"ClassControl.Agent.exe","ClassControl.Manager.exe","installconfig.ini"}
                    assert z.read("ClassControl.Agent.exe")==agent and z.read("ClassControl.Manager.exe")==manager
                    ini=z.read("installconfig.ini")
                    assert b"url=https://new.example.com\r\n" in ini and ("token="+tok+"\r\n").encode() in ini
            # Put schedules on every weekday (test independent of real local date).
            j=a.snapshot();m=j["settings"];m["weekly_schedule"]=[{"id":"daily-"+str(d),"name":"test","day":d,"start_minute":0,"end_minute":1440,"category_ids":["legacy-category-1"],"group_ids":[g1]} for d in range(7)]
            m["automatic_enabled"]=True
            a.req("/api/admin/settings",{"settings":m,"base_revision":j["settings_revision"],"confirm_enable":True})
            assert c.req("/policy.json",token=t1new)["enabled"]
            assert not c.req("/policy.json",token=t2)["enabled"]
            action(a,"group_delete",400,group_id=g1,password=OLD_PASSWORD,confirm=True)
            a.req("/api/admin/control",{"action":"allow_start","preset_id":"break-20","group_ids":[g1],"base_revision":a.snapshot()["settings_revision"]})
            stop=a.snapshot()["settings"]["allow_override"];assert stop
            assert not c.req("/policy.json",token=t1new)["enabled"]
            # Single administrator account; changing to short password permitted, old session revoked.
            j=a.snapshot()
            a.req("/api/admin/account",{"base_revision":j["server"]["credential_revision"],"username":"teacher","password":OLD_PASSWORD,"new_password":"q"},csrf="",expected=403)
            a.req("/api/admin/account",{"base_revision":j["server"]["credential_revision"],"username":"teacher","password":OLD_PASSWORD,"new_password":"q"})
            a.req("/api/admin/settings",expected=401);b.req("/api/admin/settings",expected=401)
            a.req("/api/login",{"username":"admin","password":OLD_PASSWORD},401)
            a.login("teacher","q")
            # Real process restart preserves token scopes, URL, active override, upload, account.
            server.stop();server.env["CLIENT_TOKEN"]="ignored-new-env";server.env["ADMIN_PASSWORD"]="ignored-old";server.start()
            a=server.client();c=server.client();a.login("teacher","q")
            assert a.snapshot()["settings"]["allow_override"]==stop
            assert not c.req("/policy.json",token=t1new)["enabled"]
            c.req("/policy.json",expected=401,token="ignored-new-env")
            assert read_token(a,g2,"q")==t2 and a.snapshot()["deployment_ready"]
            assert len(a.snapshot()["clients"])==0
            a.req("/api/admin/control",{"action":"allow_end","confirm":True,"base_revision":a.snapshot()["settings_revision"]})
            assert c.req("/policy.json",token=t1new)["enabled"]
            a.req("/api/admin/control",{"action":"stop"})
            assert not c.req("/policy.json",token=t1new)["enabled"]
            action(a,"group_delete",200,group_id=g2,password="q",confirm=True)
            c.req("/policy.json",expected=401,token=t2)
            action(a,"legacy_revoke",200,password="q",confirm=True)
            c.req("/policy.json",expected=401,token=OLD)
            for i in range(5):
                a.req("/api/admin/token/reveal",{"group_id":g1,"password":"bad"},403)
            a.req("/api/admin/token/reveal",{"group_id":g1,"password":"q"},429)
            assert not c.req("/policy.json",token=t1new)["enabled"]
            # Offline recovery must specify an explicit group or legacy scope.
            server.stop()
            recovery_token="z"*64
            result=subprocess.run([sys.executable,"recover.py","token","--offline-confirm"],env=server.env,cwd=ROOT,capture_output=True,text=True)
            assert result.returncode!=0
            result=subprocess.run([sys.executable,"recover.py","token","--group","class1","--offline-confirm"],input=recovery_token+"\n"+recovery_token+"\n",env=server.env,cwd=ROOT,capture_output=True,text=True)
            assert result.returncode==0 and recovery_token not in result.stdout+result.stderr,result.stderr
            result=subprocess.run([sys.executable,"recover.py","account","--offline-confirm"],input="operator\nw\nw\n",env=server.env,cwd=ROOT,capture_output=True,text=True)
            assert result.returncode==0,result.stderr
            server.start();a=server.client();c=server.client();a.login("operator","w")
            assert read_token(a,g1,"w")==recovery_token
            c.req("/policy.json",expected=401,token=t1new)
            assert not c.req("/policy.json",token=recovery_token)["enabled"]
        finally:server.stop()
    print("PASS: schema-1 migration, auth/private files, group creation/rotation/deletion/revocation, active overlay process restart, ZIP scoping, account/recovery, CSRF, conflict, rate limit")

def external():
    with tempfile.TemporaryDirectory() as data:
        p=Path(data)/"admin.env";p.write_text("ADMIN_USER=admin\nADMIN_PASSWORD=old\n")
        instance=Instance(data,{"ADMIN_ENV_FILE":str(p)})
        try:
            instance.start();a=instance.client();a.login("admin","old")
            p.write_text("bad")
            assert a.snapshot()["credential_warning"]
            p.write_text("ADMIN_USER=teacher\nADMIN_PASSWORD=new\n")
            a.req("/api/admin/settings",expected=401)
            a.login("teacher","new");j=a.snapshot();assert not j["credential_warning"]
            a.req("/api/admin/account",{"username":"teacher","password":"new","new_password":"x","base_revision":j["server"]["credential_revision"]})
            p.write_text("ADMIN_USER=removed\nADMIN_PASSWORD=wrong\n")
            a.login("teacher","x");instance.stop();instance.env["ADMIN_ENV_FILE"]="";p.unlink();instance.start()
            a=instance.client();a.login("teacher","x")
        finally:instance.stop()
    print("PASS: legacy admin.env live reload, invalid file handling, managed takeover and restart")

if __name__=="__main__": main();external()
