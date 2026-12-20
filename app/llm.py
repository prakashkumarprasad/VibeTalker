from langchain_groq import ChatGroq

from .config import GROQ_MODEL
from .tools import TOOLS

llm = ChatGroq(
    model=GROQ_MODEL,
    temperature=0
)

llm_with_tools = llm.bind_tools(tools=TOOLS)