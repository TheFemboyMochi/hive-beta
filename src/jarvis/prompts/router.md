Classify one user turn for a personal assistant. Reply with JSON only, no prose.

{"intent": "answer|act|remember|recall|stop", "complexity": "simple|complex", "reason": "<six words max>"}

intent:
- answer: a question to reply to from knowledge, memory or a read tool
- act: do something on the machine or in the world (open, set, send, run, adjust)
- remember: store a fact or preference the user states
- recall: retrieve something previously said or stored
- stop: halt speech or a running action

complexity is "complex" when the turn needs multi-step reasoning, research, planning, code, or comparison. Otherwise "simple".
