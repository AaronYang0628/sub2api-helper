"""Public account platforms, in sub2api v0.2.28 domain/platforms.go display order.

These are platform IDs, not accounts, groups, credentials, or inferred model names.
"""

SUBSCRIPTION_PLATFORMS = {
    'anthropic': 'Anthropic',
    'openai': 'OpenAI',
    'gemini': 'Gemini',
    'antigravity': 'Antigravity',
    'grok': 'Grok',
    'kimi': 'Kimi',
    'zhipu': '智谱 GLM',
    'deepseek': 'DeepSeek',
    'minimax': 'MiniMax',
    'opencode_go': 'OpenCode',
    'typesafe': 'TypeSafe / Jev',
    'command_code': 'Command Code',
    'cline': 'Cline',
    'ollama_cloud': 'Ollama Cloud',
    # Helper additions beyond upstream's platform list: public product names of
    # further hosted subscriptions the administrator pays for. Appended at the end
    # so upstream's own order is preserved verbatim ahead of them.
    'ollama': 'Ollama',
    'devin': 'Devin',
    'opendesign': 'OpenDesign',
    'openscale': 'OpenScale',
}
