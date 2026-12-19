"""Transport-independent router. Principal is bound by authenticated server."""
from .contracts import validate_request
from .response_data import validate_action_response

class Router:
    def __init__(self,context,execution,changes,git=None,jobs=None,checkpoints=None,artifact_store=None,registry=None):
        self.context,self.execution,self.changes=context,execution,changes
        self.artifact_store,self.registry=artifact_store,registry
        self.optional={"git":git,"job":jobs,"checkpoint":checkpoints}
    def call(self,principal,tool,request):
        validate_request(tool,request)
        action=request["action"]
        if (tool,action) in (("workspace","inspect"),("inspect","query")):
            result=self.context.run(principal,tool,request)
        elif (tool,action) == ("inspect","artifact"):
            result=self._artifact(principal,request)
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

    def _artifact(self,principal,request):
        result=dict(version="1.0",request_id=request["request_id"],status="failed",
                    revision=None,summary="ARTIFACT_UNAVAILABLE",diagnostics=[],artifacts=[],
                    truncated=False,next_action=None,data={},cursor=None)
        if self.artifact_store is None or self.registry is None:
            return result
        payload=request["payload"]
        offset=payload.get("offset",0)
        try:
            self.registry.authorize(principal,request["workspace_id"])
            chunk,next_offset,source_truncated=self.artifact_store.read(
                principal,request["workspace_id"],payload["id"],offset,payload.get("limit",4096))
            # Preserve whole UTF-8 characters across byte-based pages.
            try:
                content=chunk.decode("utf-8")
            except UnicodeDecodeError as exc:
                if exc.reason!="unexpected end of data" or next_offset is None or exc.start==0:
                    raise
                content=chunk[:exc.start].decode("utf-8")
                next_offset=offset+exc.start
            result.update(status="ok",summary="ok",truncated=next_offset is not None,
                          cursor=str(next_offset) if next_offset is not None else None,
                          data=dict(content=content,next_offset=next_offset,source_truncated=source_truncated))
        except PermissionError:
            result.update(status="denied",summary="DENIED")
        except (ValueError,OSError):
            pass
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
