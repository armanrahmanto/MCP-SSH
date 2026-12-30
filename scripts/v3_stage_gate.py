"""Real STDIO opt-in/migration gate using only dedicated synthetic mounts."""
import asyncio
from contextlib import asynccontextmanager, closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp_ssh.disk_guard import check_volume
from mcp_ssh.replay import canonical
from mcp_ssh.revision import snapshot

TOOLS={"workspace","inspect","execute","patch","validate","git","job","checkpoint"}


def request(workspace,action,rid,payload,revision=None):
    req=dict(version="1.0",workspace_id=workspace,action=action,request_id=rid,payload=payload)
    if revision is not None:
        req["expected_revision"]=revision
    return req


def execute(workspace,rid,revision,code):
    return request(workspace,"run",rid,{"steps":[{"argv":["python3","-B","-c",code]}]},revision)


def seed_legacy(state,pending):
    """Minimal v2 schema, no live rows copied. Keep one unresolved receipt."""
    ledger=state/"ledger"
    ledger.mkdir(mode=0o700)
    with closing(sqlite3.connect(ledger/"replay.sqlite3")) as db, db:
        db.executescript("""
            CREATE TABLE requests (principal TEXT, workspace TEXT, id TEXT, digest TEXT NOT NULL, response TEXT, PRIMARY KEY(principal,workspace,id));
            CREATE TABLE command_approvals (scope TEXT, command TEXT, PRIMARY KEY(scope,command));
            CREATE TABLE validation_evidence (principal TEXT, workspace TEXT, revision TEXT, PRIMARY KEY(principal,workspace,revision));
            CREATE TABLE jobs (id TEXT PRIMARY KEY, principal TEXT NOT NULL, workspace TEXT NOT NULL, revision TEXT NOT NULL, state TEXT NOT NULL, result TEXT);
        """)
        digest=hashlib.sha256(canonical(["execute",pending]).encode()).hexdigest()
        db.execute("INSERT INTO requests VALUES (?,?,?,?,NULL)",("stage","one",pending["request_id"],digest))
        db.execute("INSERT INTO command_approvals VALUES (?,?)",("synthetic-old-scope","python3"))


@asynccontextmanager
async def session(config,release=None):
    params=StdioServerParameters(command=sys.executable,args=["-B","-m","mcp_ssh","--prepare-delegation",str(config)],cwd=release)
    async with stdio_client(params) as (read,write):
        async with ClientSession(read,write) as client:
            await client.initialize()
            yield client


async def call(client,tool,req):
    result=await client.call_tool(tool,{"request":req})
    assert not result.isError, result
    data=result.structuredContent or json.loads(result.content[0].text)
    return data


async def completed_job(client,rid,revision):
    job=await call(client,"job",request("one","start",rid,dict(operation="execute",
        payload={"steps":[{"argv":["python3","-B","-c","print('job')"]}]}),revision))
    assert job["status"]=="accepted",job
    job_id=job["data"]["job_id"]
    for i in range(150):
        status=await call(client,"job",request("one","status",f"{rid}-poll-{i}",{"job_id":job_id}))
        if status["data"]["state"] not in ("queued","running"):
            break
        await asyncio.sleep(.1)
    assert status["data"]["state"]=="succeeded",status
    return job_id


async def main(base,previous_release=None):
    base=base.resolve(strict=True)
    if os.getuid()==0 or base.parent!=Path("/run") or not base.name.startswith("mcp-ssh-v3-gate-"):
        raise PermissionError("isolated test unit required")
    config=json.loads((base/"legacy.json").read_text())
    assert config["state_directory"]==str(base/"state")
    for name in ("one","two","state","cache-one","cache-two"):
        check_volume(base/name)
    assert not any((base/"state").iterdir())
    for name in ("one","two"):
        root=base/name
        assert not any(root.iterdir())
        (root/"fixture.txt").write_text(name)
    # A local-only fixture, no remotes. Needed to exercise additive refs action.
    subprocess.run(["/usr/bin/git","init","-q",str(base/"one")],check=True,timeout=5)
    subprocess.run(["/usr/bin/git","-C",str(base/"one"),"add","fixture.txt"],check=True,timeout=5)
    subprocess.run(["/usr/bin/git","-C",str(base/"one"),"-c","user.name=Stage",
        "-c","user.email=stage@example.invalid","-c","core.hooksPath=/dev/null","commit","-qm","fixture"],check=True,timeout=5)
    revisions={name:snapshot(base/name) for name in ("one","two")}
    pending=execute("one","stage-pending",revisions["one"],"open('must-not-exist','w').close()")
    seed_legacy(base/"state",pending)
    completed=execute("one","stage-completed",revisions["one"],"print('legacy-marker')")
    async with session(base/"legacy.json",previous_release) as client:
        assert {t.name for t in (await client.list_tools()).tools}==TOOLS
        previous=await call(client,"execute",completed)
        assert previous["status"]=="ok" and previous["artifacts"],previous
        saved=await call(client,"checkpoint",request("one","save","stage-checkpoint",dict(
            milestone="stage",task="compat",evidence=[],next_action="verify",blockers=[]),revisions["one"]))
        assert saved["status"]=="ok",saved
        job_id=await completed_job(client,"stage-job",revisions["one"])
        denied=await call(client,"execute",execute("two","stage-legacy-denied",revisions["two"],"print('no')"))
        assert denied["status"]=="denied",denied
        print("Legacy eight-tool discovery, execution, job, checkpoint and old policy: PASS",flush=True)
    async with session(base/"global.json") as client:
        assert {t.name for t in (await client.list_tools()).tools}==TOOLS|{"host"}
        replay=await call(client,"execute",completed)
        assert replay==previous,replay
        fence=await call(client,"execute",pending)
        assert fence["summary"]=="REPLAY_CONFLICT" and not (base/"one"/"must-not-exist").exists(),fence
        artifact=await call(client,"inspect",request("one","artifact","stage-old-artifact",{"id":previous["artifacts"][0]["id"]}))
        assert artifact["status"]=="ok" and "legacy-marker" in artifact["data"]["content"],artifact
        checkpoint=await call(client,"checkpoint",request("one","load","stage-old-checkpoint",{}))
        assert checkpoint["status"]=="ok",checkpoint
        oldjob=await call(client,"job",request("one","result","stage-old-job",{"job_id":job_id}))
        assert oldjob["status"]=="ok",oldjob
        print("Replay, unresolved fence, artifact, checkpoint and job across restart: PASS",flush=True)
        for name in ("one","two"):
            result=await call(client,"execute",execute(name,"stage-global-"+name,revisions[name],
                "import stage_marker; print(stage_marker.VALUE)"))
            assert result["status"]=="ok" and result["data"]["steps"][0]["stdout"].strip()==name,result
            assert result["revision"]==revisions[name],result
        refs=await call(client,"git",request("one","refs","stage-refs",{"kind":"branches"}))
        assert refs["status"]=="ok",refs
        denied=await call(client,"execute",request("one","run","stage-denied",{"steps":[{"argv":["sh","-c","true"]}]},revisions["one"]))
        assert denied["status"]=="denied",denied
        print("Global command reuse, distinct real immutable venvs, denied shell, Git refs: PASS",flush=True)
        host=await call(client,"host",dict(version="1.0",target="host",request_id="stage-host",
            action="diagnose",payload={"operations":["memory","uptime"]}))
        assert host["status"]=="ok",host
        denied=await call(client,"host",dict(version="1.0",target="host",request_id="stage-host-denied",
            action="diagnose",payload={"operations":["interfaces"]}))
        assert denied["status"]=="denied",denied
        service=await call(client,"host",dict(version="1.0",target="host",request_id="stage-host-service",
            action="service_status",payload={"service":base.name+".service"}))
        assert service["status"]=="ok",service
        print("Opt-in host diagnostics, named service status and independent allowlist: PASS",flush=True)
        if previous_release is not None:
            candidate_job=await completed_job(client,"stage-candidate-job",revisions["one"])
    async with session(base/"legacy.json",previous_release) as client:
        assert {t.name for t in (await client.list_tools()).tools}==TOOLS
        assert await call(client,"execute",completed)==previous
        assert (await call(client,"execute",pending))["summary"]=="REPLAY_CONFLICT"
        again=await call(client,"execute",execute("two","stage-legacy-denied-again",revisions["two"],"print('no')"))
        assert again["status"]=="denied",again
        if previous_release is not None:
            # Exercise actual previous runtime with candidate-created state, not only
            # replaying a response that might bypass the old execution path.
            fresh=await call(client,"execute",execute("one","stage-rollback-fresh",revisions["one"],"print('rollback-marker')"))
            assert fresh["status"]=="ok" and fresh["data"]["steps"][0]["stdout"].strip()=="rollback-marker",fresh
            artifact=await call(client,"inspect",request("one","artifact","stage-rollback-artifact",{"id":previous["artifacts"][0]["id"]}))
            assert artifact["status"]=="ok" and "legacy-marker" in artifact["data"]["content"],artifact
            checkpoint=await call(client,"checkpoint",request("one","load","stage-rollback-checkpoint",{}))
            assert checkpoint["status"]=="ok",checkpoint
            oldjob=await call(client,"job",request("one","result","stage-rollback-old-job",{"job_id":job_id}))
            assert oldjob["status"]=="ok",oldjob
            candidate=await call(client,"job",request("one","result","stage-rollback-candidate-job",{"job_id":candidate_job}))
            assert candidate["status"]=="ok",candidate
            await completed_job(client,"stage-rollback-new-job",revisions["one"])
            print("Actual previous release reopens migrated ledger, replay/fence, candidate job and fresh execution/job: PASS",flush=True)
        else:
            print("Return to legacy configuration on same synthetic ledger: PASS",flush=True)
    with closing(sqlite3.connect(base/"state"/"ledger"/"replay.sqlite3")) as db:
        assert db.execute("SELECT response FROM requests WHERE principal='stage' AND workspace='one' AND id='stage-pending'").fetchone()==(None,)
        assert db.execute("SELECT command FROM command_approvals WHERE scope='synthetic-old-scope'").fetchone()==("python3",)
    assert all(snapshot(base/name)==revisions[name] for name in ("one","two"))
    print("Legacy SQL rows and workspace source revisions preserved: PASS",flush=True)
    print("V3 STAGING COMPATIBILITY GATE PASS (synthetic state; no live connector or services changed)",flush=True)


if __name__=="__main__":
    asyncio.run(main(Path(sys.argv[1]),Path(sys.argv[2]).resolve(strict=True) if len(sys.argv)==3 else None))
