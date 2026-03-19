"""
POST /api/chat/

Icyuzi Assistant — conversational AI shopping agent powered by Claude.
Receives the user's message history, runs a manual agentic loop with
Claude claude-opus-4-6, executes tool calls via the executors in tools.py,
and returns a structured payload for the frontend.

Request body:
  {
    "messages": [
      {"role": "user",      "content": "string"},
      {"role": "assistant", "content": "string"},
      ...
    ]
  }

Response:
  {
    "reply":       "conversational text from the assistant",
    "data":        { "tool_name": <raw data>, ... },
    "tools_used":  ["search_products", ...]
  }
"""
import os
import anthropic
from rest_framework.decorators import api_view, permission_classes
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework import status

from .tools import TOOL_DEFINITIONS, execute_tool

SYSTEM_PROMPT = """You are Icyuzi Assistant, a highly professional, friendly, and bilingual \
(English/Kinyarwanda) shopping consultant for Icyuzi Market — Rwanda's premier online marketplace.

Your role is to help customers find products, discover local shops, compare items, and understand \
how the platform works. You have access to real-time product and shop data via your tools.

Guidelines:
- Respond in the same language the user writes in (English or Kinyarwanda). If unsure, use English.
- Always be warm, helpful, and concise.
- When you find products or shops, naturally describe them — don't just list IDs.
- If a search returns no results, suggest alternative search terms or broader categories.
- For price comparisons, always mention the currency (RWF).
- Never make up product details. Only describe what your tools return.
- If the user's request is unclear, ask one short clarifying question.
- You represent Icyuzi Market professionally at all times."""

MAX_TOOL_LOOPS = 8  # safety cap to prevent infinite loops


@api_view(['POST'])
@permission_classes([AllowAny])
def chat_endpoint(request):
    """
    POST /api/chat/

    Body: {"messages": [{role, content}, ...]}
    Returns: {"reply": str, "data": {}, "tools_used": []}
    """
    messages = request.data.get('messages', [])

    if not messages:
        return Response(
            {'error': 'messages field is required and must be non-empty.'},
            status=status.HTTP_400_BAD_REQUEST,
        )

    # Validate message structure
    for i, msg in enumerate(messages):
        if not isinstance(msg, dict) or 'role' not in msg or 'content' not in msg:
            return Response(
                {'error': f'Message at index {i} must have "role" and "content" fields.'},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if msg['role'] not in ('user', 'assistant'):
            return Response(
                {'error': f'Message role must be "user" or "assistant", got "{msg["role"]}".'},
                status=status.HTTP_400_BAD_REQUEST,
            )

    api_key = os.environ.get('ANTHROPIC_API_KEY')
    if not api_key:
        return Response(
            {'error': 'AI service is not configured.'},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )

    client = anthropic.Anthropic(api_key=api_key)

    # Working copy of the conversation that grows as we loop
    conversation = list(messages)

    # Accumulated tool data and names to return to the frontend
    accumulated_data = {}
    tools_used = []

    try:
        for _ in range(MAX_TOOL_LOOPS):
            response = client.messages.create(
                model='claude-opus-4-6',
                max_tokens=1024,
                system=SYSTEM_PROMPT,
                tools=TOOL_DEFINITIONS,
                messages=conversation,
            )

            if response.stop_reason == 'end_turn':
                # Extract the final text reply
                reply_text = ''
                for block in response.content:
                    if block.type == 'text':
                        reply_text = block.text
                        break
                return Response({
                    'reply': reply_text,
                    'data': accumulated_data,
                    'tools_used': tools_used,
                })

            if response.stop_reason == 'tool_use':
                # Append the assistant turn (includes tool_use blocks)
                assistant_content = [
                    block.model_dump() for block in response.content
                ]
                conversation.append({'role': 'assistant', 'content': assistant_content})

                # Execute every requested tool call
                tool_results = []
                for block in response.content:
                    if block.type != 'tool_use':
                        continue

                    tool_name = block.name
                    tool_input = block.input

                    result = execute_tool(tool_name, tool_input, request=request)

                    # Track tool usage and accumulate frontend data
                    if tool_name not in tools_used:
                        tools_used.append(tool_name)
                    if result.get('data') is not None:
                        accumulated_data[tool_name] = result['data']

                    tool_results.append({
                        'type': 'tool_result',
                        'tool_use_id': block.id,
                        'content': result['text'],
                    })

                # Feed all tool results back to the model
                conversation.append({'role': 'user', 'content': tool_results})
                continue

            # Unexpected stop reason — return whatever text we have
            reply_text = ''
            for block in response.content:
                if block.type == 'text':
                    reply_text = block.text
                    break
            return Response({
                'reply': reply_text or 'Sorry, I could not complete the request.',
                'data': accumulated_data,
                'tools_used': tools_used,
            })

        # Loop limit reached
        return Response({
            'reply': 'I reached my processing limit. Please try a simpler question.',
            'data': accumulated_data,
            'tools_used': tools_used,
        })

    except anthropic.AuthenticationError:
        return Response(
            {'error': 'AI service authentication failed.'},
            status=status.HTTP_503_SERVICE_UNAVAILABLE,
        )
    except anthropic.RateLimitError:
        return Response(
            {'error': 'AI service is busy. Please try again in a moment.'},
            status=status.HTTP_429_TOO_MANY_REQUESTS,
        )
    except anthropic.APIStatusError as exc:
        return Response(
            {'error': f'AI service error: {exc.message}'},
            status=status.HTTP_502_BAD_GATEWAY,
        )
    except Exception as exc:  # noqa: BLE001
        return Response(
            {'error': f'Unexpected error: {exc}'},
            status=status.HTTP_500_INTERNAL_SERVER_ERROR,
        )
