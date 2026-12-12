"""Run one question through the new UI API's event flow (web.chat_events) and inspect the state left on screen.

Tests that once checked the step-by-step output of the old Gradio chat function now check the same
expectations against this result.
"""

import types

from lawbot import web


def run(app, question, remember=None):
    """Return text (final screen text), sources (groups), src (article card text), stats, status, error (message), kind, done, events."""
    r = types.SimpleNamespace(text='', sources=None, stats='', status=None, error=None, kind=None, done=None, events=[])
    for event, data in web.chat_events(app, question, remember):
        r.events.append((event, data))
        if event in ('answer', 'done'):
            r.text = data['text']
        if event == 'done':
            r.done = data
        elif event == 'sources':
            r.sources = data['groups']
        elif event == 'stats':
            r.stats = data['text']
        elif event == 'status':
            r.status = data['text']
        elif event == 'error':
            r.kind, r.error = data['kind'], data['message']
    r.src = sources_text(r.sources or [])
    return r


def sources_text(groups):
    """Flatten article card groups into one text: group title, then a 'title · score' line and body per card."""
    out = []
    for g in groups:
        if g['label']:
            out.append(g['label'])
        out += [f'{i["title"]} · {i["scores"]}\n{i["body"]}' for i in g['items']]
    return '\n\n'.join(out)
