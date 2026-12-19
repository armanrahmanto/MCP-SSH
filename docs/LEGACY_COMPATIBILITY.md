# Legacy interface baseline
Observed connector-advertised tools on 2026-12-20 (not raw MCP wire schema):
- ping(), system_info(), test_execution(), system_status()
- list_files(path=".")
- read_file(path, start=1, lines=200)
- write_file(path, content)
- execute_command(args: string[], cwd=".", timeout=120)
Keep legacy endpoint unchanged; v2 is separate. Do not silently translate legacy writes into v2 without revision/idempotency. Actual wire schemas and harmless behavior comparison remain M0/M1 gate items; no live write or execution tests performed here.
Response data schema uses action context supplied by dispatcher. Runtime must bind response to request ID, authorization, revision and actual evidence; schema validation alone does not prove execution.
