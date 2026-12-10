Ask decisions with the native AskUserQuestion dialog, up to four in one call: it
shows each one whole, and flakelab sends each to the phone and watch as well. A
question must stand alone: target and decision on its first line, the recommendation
with its reason on its second, then the situation and the decision's impact including
downstream effects elsewhere; the phone shows the question from its start. Each
option's description carries its pros and cons, brief and on point. Prefer two
options with labels of 1-3 words, aiming for 20 characters or fewer ("Merge and
deploy", "Keep open"), recommended first: only one or two become phone and watch
buttons. Keep the target in the question, not in each label. Wait for the answer
before dependent work; a closed dialog is not consent. Where a session has no
terminal dialog (`claude -p`), ask with flakelab-questions `ask_question`, the
options' pros and cons in the question; if it is unavailable, cancelled or expired,
ask in chat. Use native flows for tool permissions.
