# LangGraph framework integration fixture

Source: LangChain's MIT-licensed Graph API quickstart, pinned in `upstream/SOURCE.json`; original source and license are retained. This is an upstream-derived reference Agent, not a customer-owned production Agent.

Preserved: MessagesState with append reducer, model node, actual StructuredTool invocation, ToolMessage, conditional routing and graph compilation/invocation. Adaptations: import equivalent tools/messages from langchain-core; replace remote model with an explicitly named deterministic stub; stdin/stdout contract; persist arithmetic result as an explicit Workspace file; return structured trace and measured package/import/memory information. Display/LangSmith tracing are omitted because the guest is offline. `ToolMessage` observation is serialized as text.

The actual LangGraph package executes the graph. The stub requests one add tool call then returns its observation; no real LLM, MCP gateway or remote API is involved. `delay_after_write` supports cancellation validation and is test Agent code, not a product fault switch.

Profile: `langgraph-v1`. Register the exact file bytes and SHA256 using the Agent API. The default first run adds 3+4=7; a second run uses the Workspace result and adds 4 again, producing 11. Results label `model_mode=deterministic_stub` and `real_model_call=false`.
