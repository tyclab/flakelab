Ask decisions with your built-in `ask_question` dialog, several in one call: it shows
each question whole in the terminal, and with Remote Control on it is answered at
antigravity.google.com as well. A question must stand alone: target and decision on
its first line, the recommendation with its reason on its second, then, brief and on
point, each option's pros and cons and the decision's impact including downstream
effects elsewhere. The options are bare labels, so all of that goes in the question.
Prefer two labels of 1-3 words, aiming for 20 characters or fewer ("Merge and
deploy", "Keep open"), recommended first; keep the target in the question, not in
each label. Wait for the answer before dependent work; a skipped dialog is not
consent. Where a session has no terminal dialog (`agy -p`), ask with flakelab-questions
`ask_question`, which in agy is
`mcp_flakelab_questions_ask_question` on the MCP server `flakelab_questions`; if it
is unavailable, cancelled or expired, ask in chat. Use native flows for tool
permissions.
