"""Transport-independent router. Principal is bound by authenticated server."""
from .contracts import SCHEMA, validate_request
from .response_data import validate_action_response

class Router:
    def __init__(self,context,execution,changes,git=None,jobs=None,checkpoints=None,artifact_store=None,registry=None,workspace_admin=None,command_approval=None,host=None,network=None):
        self.context,self.execution,self.changes=context,execution,changes
        self.artifact_store,self.registry=artifact_store,registry
        self.workspace_admin=workspace_admin
        self.command_approval=command_approval
        self.host=host
        self.network=network
        self.optional={"git":git,"job":jobs,"checkpoint":checkpoints}
    def call(self,principal,tool,request):
        if tool == "host" and self.host is not None:
            return self.host.run(principal,request)
        if tool == "network" and self.network is not None:
            return self.network.run(principal,request)
        validate_request(tool,request)
        action=request["action"]
        if (tool,action) in (("workspace","inspect"),("inspect","query")):
            result=self.context.run(principal,tool,request)
        elif tool=="workspace" and action in ("catalog","provision","provision_status") and self.workspace_admin is not None:
            result=self.workspace_admin.run(principal,tool,request)
        elif (tool,action) == ("inspect","artifact"):
            result=self._artifact(principal,request)
        elif tool in ("execute","validate") and request["payload"].get("mode")=="async" and self.optional["job"] is not None:
            job_request=dict(request,action="start",payload={"operation":tool,"payload":request["payload"]})
            result=self.optional["job"].run(principal,"job",job_request)
            job_id=result["data"].get("job_id")
            result=dict(result,data={"job_id":job_id} if job_id else {})
        elif tool=="execute" and action=="run":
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
    from typing import Annotated
    from pydantic import WithJsonSchema
    from mcp.server.fastmcp import FastMCP, Context
    if not principal:
        raise ValueError("authenticated principal required")
    server=FastMCP("MCP-SSH-v2")
    # Keep the wire envelope and runtime validator unchanged. Publish the same
    # action-specific contract via tools/list instead of an untyped dictionary.
    descriptions = {
        "workspace": "inspect: payload {paths?,queries?,include_rules?}; head/dirty come from authorized Git status; null means unknown. revision is a workspace snapshot, not Git HEAD. catalog: payload {} (workspace_id any); provision: payload {} (approved workspace_id, creates workspace and enables pull-only Git); provision_status: payload {} (same workspace_id, latest result). Owner must install admin socket and approve repository once.",
        "inspect": "query: payload {ranges?:[{path,start_line,end_line}],symbols?,text?,dependencies?,cursor?}; artifact: payload {id,offset?,limit?}.",
        "execute": "run: payload {steps:[{argv,cwd?,timeout_s?}],fail_fast?,mode?}; expected_revision required. authorize: payload {commands:[name,...]} prompts user for persistent exact execute permissions, no execution; requires owner-enabled trusted client.",
        "patch": "apply/dry_run: payload {edits,expected_hashes,validation_profile?}; unified diff not implemented. expected_revision required for apply. Hashes map paths to SHA256 or null for absent files.",
        "validate": "run: payload {profile?,mode?}; omitted/auto profile uses owner default or unique configured profile; valid exact evidence reused unless force=true. Discover profiles with git/development_status. expected_revision required.",
        "git": "development_status {base_head?,profile?,detail?}: local metadata only by default; detail=true includes review, configured profiles and validation evidence; finalize {base_head?,profile?,mode?,review_id?,message?,expected_remote_head?,artifact_only?}: reuse validation, run missing profile, emit connector publication bundle by default; explicit reviewed commit/publish supported. reconcile {target_head}: fetch approved base and advance clean or exactly identical worktree without overwriting files. status: payload {}; sync {expected_remote_head} (approved base branch, clean worktree); fetch {expected_remote_head} (approved base, no checkout); refs {kind?,prefix?,limit?}; merge {target_head} (local fast-forward only); tag {name,target_head} (local); review {base_head?,format?,paths?,cursor?} (prefer format=manifest for tree identity; paths requests literal selective diff; legacy full diff remains available); branch {name,base_head?}; switch {name} (existing local branch, clean tree); commit {message,review_id,base_head?}; push {review_id,expected_remote_head}; publish {review_id,message,expected_remote_head}. Except status/review/refs, expected_revision required; remote operations need approved target.",
        "job": "start: payload {operation:execute|validate,payload}; status/result/cancel: payload {job_id,cursor?}; start/cancel require expected_revision.",
        "checkpoint": "save: payload {milestone,task,evidence,next_action,blockers,fence?}; expected_revision required. load: payload {checkpoint_id?,task?,fence?}.",
    }
    def register(name):
        contract = SCHEMA["$defs"][name]
        branches = contract["oneOf"]
        common = branches[0]["properties"]
        schema = dict(type="object", oneOf=branches, properties={
            "version": dict(type="string", const="1.0"),
            "workspace_id": common["workspace_id"],
            "request_id": common["request_id"],
            "action": dict(type="string", enum=[b["properties"]["action"]["const"] for b in branches]),
            "payload": dict(type="object"),
            **({"expected_revision": dict(type="string", minLength=1)}
               if any("expected_revision" in b["properties"] for b in branches) else {}),
        }, required=["version","workspace_id","request_id","action","payload"],
            additionalProperties=False)
        if name == "execute":
            async def invoke(request: Annotated[dict, WithJsonSchema(schema)], ctx: Context) -> dict:
                if request.get("action") == "authorize" and getattr(router,"command_approval",None) is not None:
                    return await router.command_approval.authorize(principal,request,ctx)
                return router.call(principal,name,request)
        else:
            def invoke(request: Annotated[dict, WithJsonSchema(schema)]) -> dict:
                return router.call(principal,name,request)
        invoke.__name__=name
        server.tool(name=name, description=(
            'request={version:"1.0",workspace_id,request_id,action,payload,expected_revision?}. '
            'Use a unique request_id and the last returned revision for mutations. '
            + descriptions[name]))(invoke)
    for name in ("workspace","inspect","execute","patch","validate","git","job","checkpoint"):
        register(name)
    if getattr(router,"host",None) is not None:
        schema=router.host.schema
        async def host(request: Annotated[dict, WithJsonSchema(schema)]) -> dict:
            import anyio
            return await anyio.to_thread.run_sync(router.call,principal,"host",request)
        server.tool(name="host", description=(
            'Explicit host context, no workspace. request={version:"1.0",target:"host",request_id,action,payload}. '
            'catalog {}; diagnose {operations:[memory,disk,uptime,vmstat,processes,sockets,interfaces]}; '
            'service_status {service:"approved.service"}. Only owner-enabled operations and exact units. '
            'Processes: top 25 RSS, no argv/names; sockets: aggregate only. No shell or raw logs. ' +
            ('package_status/package_plan {packages:[...]}; simulation only. ' if router.host.packages else '') +
            ('journal_summary {service}; bounded warning metadata only. ' if router.host.journals else '') +
            ('service_restart {service}; restart_status {operation_id} (original restart request_id). Approved non-production only.'
             if router.host.restart_enabled else 'Read-only; restart disabled.')))(host)
    if getattr(router, "network", None) is not None:
        schema = router.network.schema
        async def network(request: Annotated[dict, WithJsonSchema(schema)]) -> dict:
            import anyio
            return await anyio.to_thread.run_sync(router.call, principal, "network", request)
        server.tool(name="network", description=(
            'Owner-approved public HTTPS GET and WSS handshake only. Workspace required. '
            'request={version:"1.0",workspace_id,request_id,action,payload}. '
            'catalog {}; probe {endpoint:"approved-alias"}. No arbitrary URLs, credentials, redirects or sandbox egress.'))(network)
    return server

