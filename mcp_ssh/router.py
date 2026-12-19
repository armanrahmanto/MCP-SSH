"""Transport-independent router. Principal is bound by authenticated server."""
from .contracts import validate_request
from .response_data import validate_action_response

class Router:
    def __init__(self,context,execution,changes,git=None,jobs=None,checkpoints=None):
        self.context,self.execution,self.changes=context,execution,changes
        self.optional={"git":git,"job":jobs,"checkpoint":checkpoints}
    def call(self,principal,tool,request):
        validate_request(tool,request)
        action=request["action"]
        if (tool,action) in (("workspace","inspect"),("inspect","query")):
            result=self.context.run(principal,tool,request)
        elif tool in ("execute","validate") and request["payload"].get("mode")=="async" and self.optional["job"] is not None:
            job_request=dict(request,action="start",payload={"operation":tool,"payload":request["payload"]})
            result=self.optional["job"].run(principal,"job",job_request)
            job_id=result["data"].get("job_id")
            result=dict(result,data={"job_id":job_id} if job_id else {})
        elif tool=="execute":
            result=self.execution.execute(principal,request)
        elif tool in ("patch","validate"):
            result=self.changes.run(principal,tool,request)
        elif self.optional.get(tool) is not None:
            result=self.optional[tool].run(principal,tool,request)
        else:
            result=dict(version="1.0",request_id=request["request_id"],status="failed",revision=None,
                        summary="FEATURE_UNAVAILABLE",diagnostics=[],artifacts=[],truncated=False,next_action=None,data={},cursor=None)
        validate_action_response(tool,action,result)
        return result

def build_mcp(router,principal):
    from mcp.server.fastmcp import FastMCP
    if not principal:
        raise ValueError("authenticated principal required")
    server=FastMCP("MCP-SSH-v2")
    def register(name):
        def invoke(request:dict)->dict:
            return router.call(principal,name,request)
        invoke.__name__=name
        server.tool(name=name)(invoke)
    for name in ("workspace","inspect","execute","patch","validate","git","job","checkpoint"):
        register(name)
    return server
