"""Disposable local UI fixture: publications are real metadata; no guest/model runs."""
import base64,hashlib,os
os.environ.setdefault('AGENTONE_PREVIEW_PORT','18236')
from validation import v03_platform_preview as base
from provider.conversations import Conversations

domain=Conversations(base.api.store)
source=b'import json\nprint(json.dumps({"protocol":"agentone-conversation-v2","assistant_message":"fixture","result":{}}))\n'
registration={'name':'研究报告 Agent','source_b64':base64.b64encode(source).decode(),'sha256':hashlib.sha256(source).hexdigest(),'dependency_profile':'stdlib-v1','input_mode':'text','prompt_mode':'external'}
policy={'runtime_kind':'vm','timeout_seconds':180,'memory_operations':[],'mcp_tools':[],'model':False}
agent=domain.register('developer',registration,'fixture-agent')
domain.publish('developer',agent['id'],policy,'原始研究指令','fixture-pub-1')
domain.publish('developer',agent['id'],policy,'新版研究指令，增加出处','fixture-pub-2')
other=domain.register('operator',registration|{'name':'管理员独立 Agent'},'fixture-agent')
domain.publish('operator',other['id'],policy,'管理员自己的指令','fixture-pub-1')
if __name__=='__main__':
    print('Fixture root: '+str(base.root),flush=True)
    try:base.uvicorn.run(base.app,host='127.0.0.1',port=base.port,log_level='warning',access_log=False)
    finally:
        if base.fixture_monitor:base.fixture_monitor.stop()
