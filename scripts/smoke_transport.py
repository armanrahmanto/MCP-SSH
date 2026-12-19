"""Isolated MCP protocol smoke test; does not exercise sandbox or external transport."""
import sys
import asyncio,tempfile,pathlib,json
from mcp.shared.memory import create_connected_server_and_client_session
from mcp_ssh.service import create_server
from mcp_ssh.registry import Workspace
from mcp_ssh.command_policy import CommandPolicy
async def main():
    with tempfile.TemporaryDirectory() as d:
        root=pathlib.Path(d)
        w=root/'work'; w.mkdir()
        state=root/'state'; state.mkdir(mode=0o700)
        for name,body in {'AGENTS.md':'test only','PROJECT_STATE.md':'test state','a.py':'foo = 1'}.items(): (w/name).write_text(body)
        server=create_server('bootstrap-test',{'demo':Workspace(w,frozenset({'bootstrap-test'}),CommandPolicy(frozenset(),frozenset()))}, {},state,sys.argv[1])
        async with create_connected_server_and_client_session(server) as client:
            names={x.name for x in (await client.list_tools()).tools}
            assert names=={'workspace','inspect','execute','patch','validate','git','job','checkpoint'},names
            print('tool discovery: 8/8')
            async def call(tool,r):
                out=await client.call_tool(tool,{'request':r})
                assert not out.isError,out
                return out.structuredContent or json.loads(out.content[0].text)
            req=dict(version='1.0',workspace_id='demo',request_id='smoke1',action='inspect',payload={'paths':['a.py']})
            ok=await call('workspace',req)
            assert ok['status']=='ok' and ok['revision'],ok
            print('authorized inspection: PASS')
            denied=await call('workspace',dict(req,workspace_id='unknown',request_id='smoke2'))
            assert denied['status']=='denied',denied
            print('unregistered workspace rejection: PASS')
            save=await call('checkpoint',dict(req,request_id='smoke3',action='save',expected_revision=ok['revision'],payload={'milestone':'smoke','task':'test','evidence':[],'next_action':'none','blockers':[]}))
            print('local checkpoint save:',save['status'])
            assert save['status']=='ok',save
            load=await call('checkpoint',dict(req,request_id='smoke4',action='load',payload={}))
            assert load['status']=='ok',load
            print('local checkpoint load: PASS')
if __name__ == '__main__':
    if len(sys.argv) != 2:
        raise SystemExit('Usage: python -m scripts.smoke_transport <existing-cgroup-directory>')
    asyncio.run(main())
