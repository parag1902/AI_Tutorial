import ast
import json
import operator
import os

from dotenv import load_dotenv
from groq import Groq
from tavily import TavilyClient

# Load environment variables from .env (automatically searches parent folders too)
load_dotenv()

GROQ_API_KEY = os.getenv("GROQ_API_KEY")
TRAVILY_API_KEY = os.getenv("TRAVILY_API_KEY") or os.getenv("TAVILY_API_KEY")

MODEL = "openai/gpt-oss-120b"

# Initialize Groq client
groq_client = Groq(api_key=GROQ_API_KEY)


# ---------------------------------------------------------------------------
# Tool 1: Web Search (Tavily)
# ---------------------------------------------------------------------------
def web_search(query: str) -> str:
    """Search the web using Tavily and return a concise answer with sources."""
    if not TRAVILY_API_KEY:
        return "Error: TRAVILY_API_KEY is not set in the .env file."

    try:
        tavily_client = TavilyClient(api_key=TRAVILY_API_KEY)
        response = tavily_client.search(
            query=query,
            search_depth="basic",
            include_answer=True,
            max_results=5,
        )

        parts = []
        if response.get("answer"):
            parts.append(f"Answer: {response['answer']}")

        results = response.get("results", [])
        if results:
            formatted_results = []
            for item in results:
                title = item.get("title", "No title")
                url = item.get("url", "")
                content = item.get("content", "")
                formatted_results.append(f"- {title} ({url}): {content}")
            parts.append("Sources:\n" + "\n".join(formatted_results))

        return "\n\n".join(parts) if parts else "No search results found."
    except Exception as exc:
        return f"Error performing web search: {exc}"


# ---------------------------------------------------------------------------
# Tool 2: Calculator (safe AST-based evaluation for basic math operations)
# ---------------------------------------------------------------------------
_BINARY_OPERATORS = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod,
    ast.Pow: operator.pow,
}

_UNARY_OPERATORS = {
    ast.UAdd: operator.pos,
    ast.USub: operator.neg,
}


def _eval_ast_node(node: ast.AST) -> float | int:
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _BINARY_OPERATORS:
        left = _eval_ast_node(node.left)
        right = _eval_ast_node(node.right)
        return _BINARY_OPERATORS[type(node.op)](left, right)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY_OPERATORS:
        operand = _eval_ast_node(node.operand)
        return _UNARY_OPERATORS[type(node.op)](operand)
    raise ValueError(f"Unsupported expression element: {ast.dump(node)}")


def calculator(expression: str) -> str:
    """Evaluate a basic mathematical expression string such as '2*2'."""
    try:
        parsed = ast.parse(expression.strip(), mode="eval")
        result = _eval_ast_node(parsed.body)
        # Format whole floats cleanly (e.g., 4.0 -> 4)
        if isinstance(result, float) and result.is_integer():
            result = int(result)
        return str(result)
    except ZeroDivisionError:
        return "Error: Division by zero."
    except Exception as exc:
        return f"Error evaluating expression '{expression}': {exc}"


# ---------------------------------------------------------------------------
# Standard Tool Definitions (OpenAI / Groq Function-Calling Schema)
# ---------------------------------------------------------------------------
tools = [
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": (
                "Search the web using Tavily to find up-to-date information, "
                "facts, news, or answers to general knowledge questions."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "The search query to look up on the web.",
                    }
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "calculator",
            "description": (
                "Perform basic mathematical calculations from a string expression "
                "such as '2*2', '(10 + 5) / 3', or '2 ** 8'."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "expression": {
                        "type": "string",
                        "description": (
                            "The mathematical expression to evaluate. Supports "
                            "+, -, *, /, //, %, **, and parentheses."
                        ),
                    }
                },
                "required": ["expression"],
            },
        },
    },
]

# Mapping from tool name to Python function
AVAILABLE_TOOLS = {
    "web_search": web_search,
    "calculator": calculator,
}


# ---------------------------------------------------------------------------
# Agent Loop
# ---------------------------------------------------------------------------
def run_agent(user_query: str, max_iterations: int = 5) -> str:
    """Send a query to the Groq LLM, let it decide which tool(s) to call, and return the answer."""
    messages = [
        {
            "role": "system",
            "content": (
                "You are a helpful AI assistant with access to two tools: "
                "'web_search' for looking up information online and 'calculator' "
                "for solving mathematical expressions. Use the appropriate tool(s) "
                "whenever needed to give accurate answers."
            ),
        },
        {
            "role": "user",
            "content": user_query,
        },
    ]

    for _ in range(max_iterations):
        response = groq_client.chat.completions.create(
            model=MODEL,
            messages=messages,
            tools=tools,
            tool_choice="auto",
        )

        response_message = response.choices[0].message
        tool_calls = response_message.tool_calls

        # If the LLM did not request any tool call, return its final answer
        if not tool_calls:
            return response_message.content or ""

        # Append the assistant's tool-call request to conversation history
        messages.append(
            {
                "role": "assistant",
                "content": response_message.content or "",
                "tool_calls": [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.function.name,
                            "arguments": tc.function.arguments,
                        },
                    }
                    for tc in tool_calls
                ],
            }
        )

        # Execute each requested tool and feed results back to the LLM
        for tool_call in tool_calls:
            function_name = tool_call.function.name
            tool_fn = AVAILABLE_TOOLS.get(function_name)

            if tool_fn is None:
                tool_output = f"Error: Unknown tool '{function_name}'."
            else:
                try:
                    function_args = json.loads(tool_call.function.arguments or "{}")
                    tool_output = tool_fn(**function_args)
                except Exception as exc:
                    tool_output = f"Error calling tool '{function_name}': {exc}"

            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tool_call.id,
                    "name": function_name,
                    "content": str(tool_output),
                }
            )

    return "Reached maximum tool-calling iterations without a final answer."


if __name__ == "__main__":
    user_input = input("Enter your query: ").strip()
    if user_input:
        answer = run_agent(user_input)
        print("\nAnswer:\n" + answer)
