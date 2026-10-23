# Adapted from LangChain's MIT-licensed LangGraph Graph API quickstart.
# Pinned original and license are in upstream/. Model replacement is explicit.
import importlib.metadata
import json
import operator
import pathlib
import platform
import resource
import sys
import time
import runpy
from typing import Annotated, Literal
from typing_extensions import TypedDict
from langchain_core.tools import tool
from langchain_core.messages import AnyMessage, SystemMessage, HumanMessage, AIMessage, ToolMessage
from langgraph.graph import StateGraph, START, END
import langgraph.graph

context = json.load(sys.stdin)
work = pathlib.Path(context['workspace']['path'])
state_file = work / 'arithmetic.json'
capability = runpy.run_path('/workspace/capability_client.py')['call']
memory_read = capability('get','counter')
assert memory_read['ok'], memory_read
prior = {'last_result':memory_read['value'] if memory_read['found'] else 3, 'runs':0}
memory_writes = []
params = context['input']
a = int(params.get('a',prior['last_result']))
b = int(params.get('b',4))
trace = []


@tool
def multiply(a: int, b: int) -> int:
    """Multiply a and b."""
    return a*b


@tool
def add(a: int, b: int) -> int:
    """Add a and b."""
    answer = a+b
    memory_writes.append(capability('put','counter',answer))
    return answer


@tool
def divide(a: int, b: int) -> float:
    """Divide a by b."""
    return a/b


class DeterministicModel:
    """Test replacement only: never calls an LLM or sends network requests."""
    def bind_tools(self, tools):
        return self

    def invoke(self, messages):
        if isinstance(messages[-1],ToolMessage):
            return AIMessage(content=messages[-1].content)
        return AIMessage(content='',tool_calls=[{'name':'add','args':{'a':a,'b':b},'id':'addition-1','type':'tool_call'}])


tools = [add,multiply,divide]
tools_by_name = {tool.name:tool for tool in tools}
model_with_tools = DeterministicModel().bind_tools(tools)


class MessagesState(TypedDict):
    messages: Annotated[list[AnyMessage],operator.add]
    llm_calls: int


def llm_call(state: dict):
    trace.append({'node':'llm_call','model_mode':'deterministic_stub'})
    return {'messages':[model_with_tools.invoke([SystemMessage(content='Perform arithmetic using the supplied tools.')]+state['messages'])],
            'llm_calls':state.get('llm_calls',0)+1}


def tool_node(state: dict):
    result=[]
    for tool_call in state['messages'][-1].tool_calls:
        tool=tools_by_name[tool_call['name']]
        observation=tool.invoke(tool_call['args'])
        trace.append({'node':'tool_node','tool':tool_call['name'],'args':tool_call['args'],'result':observation})
        result.append(ToolMessage(content=str(observation),tool_call_id=tool_call['id']))
    return {'messages':result}


def should_continue(state: MessagesState) -> Literal['tool_node','__end__']:
    last_message=state['messages'][-1]
    if last_message.tool_calls:
        return 'tool_node'
    return END


agent_builder=StateGraph(MessagesState)
agent_builder.add_node('llm_call',llm_call)
agent_builder.add_node('tool_node',tool_node)
agent_builder.add_edge(START,'llm_call')
agent_builder.add_conditional_edges('llm_call',should_continue,['tool_node',END])
agent_builder.add_edge('tool_node','llm_call')
agent=agent_builder.compile()
state=agent.invoke({'messages':[HumanMessage(content=f'Add {a} and {b}.')]},{'recursion_limit':10})
answer=int(state['messages'][-1].content)
if params.get('mode') == 'hold_after_memory_write':
    time.sleep(5)
    memory_writes.append(capability('put','counter',999))
if params.get('mode')=='delay_after_write':
    time.sleep(120)
result={'framework':'langgraph','model_mode':'deterministic_stub','real_model_call':False,
        'packages':{name:importlib.metadata.version(name) for name in ('langgraph','langchain-core','pydantic')},
        'module_origin':langgraph.graph.__file__,'python':platform.python_version(),
        'peak_rss_kb':resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        'answer':answer,'previous_result':prior['last_result'],'run_count':prior['runs']+1,
        'model_calls':state['llm_calls'],'trace':trace,'memory_read':memory_read,'memory_writes':memory_writes}
print(json.dumps({'protocol':'agentone-python-v1','result':result}))
