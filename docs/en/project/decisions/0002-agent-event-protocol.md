# 0002. Agent event protocol

Status: Accepted on 2026-12-19 (#76). Issue: #68.

## Context

Today the agent streams typed events of its own design over one WebSocket
(`app/services/agent_session.py`: `user_prompt`, `model_request_start`, `tool_call`, `ask_user`,
`message_saved`, `complete`). Release 0.2.0 needs the same stream in three more places: an SSE
endpoint for integrations that use an API key (block F), events of specialist agents inside one
turn (block F), and progress of jobs started from a chat (block C). A second custom format would
duplicate the first; extending the first without a specification makes every client a special
case.

The Agent-User Interaction protocol (AG-UI), introduced by CopilotKit, is an open standard for
the events between an agent and its interface: run lifecycle, text messages, tool calls, state
snapshots and deltas, and custom events. Pydantic AI supports it natively and can encode its own
events as AG-UI events with run and thread identifiers assigned by the application. LangGraph
also has AG-UI integrations. Keelstone's default framework is Pydantic AI and the second
supported framework is LangGraph.

## Options

1. Keep the custom format and document it.
2. Adopt AG-UI as the wire format, with Keelstone events expressed as AG-UI custom events.
3. Adopt the Vercel AI data stream protocol, also supported by Pydantic AI.

## Decision

Option 2. The wire format of every agent stream is AG-UI, on both transports:

- **One internal stream.** A turn produces framework events; an adapter per framework turns them
  into AG-UI events. Transports only serialize: SSE writes each event as a `data:` line;
  WebSocket sends each event as one JSON message, and carries the return channel (stop, answers
  to clarifying questions) as typed client messages.
- **Identifiers.** `threadId` is the conversation id, `runId` is the turn id. Both appear in logs
  and spans (block B).
- **Sequence numbers.** Every event carries a monotonic sequence number per run in its metadata,
  so a client resumes with the last number it received (`Last-Event-ID` on SSE, a resume
  message on WebSocket). The server keeps the events of a running turn in Redis Streams for the
  turn's time budget.
- **Keelstone events as custom events**, each with a versioned name and a JSON schema published
  with the API contract: `keelstone.ask_user`, `keelstone.sources` (structured citations),
  `keelstone.job` (id, status, progress of a job started by a tool), `keelstone.usage`
  (tokens of the turn), `keelstone.error` (stable code and translated message, never exception
  text).
- **Specialist agents** emit their events into the same run, marked with the agent name in the
  event metadata.
- **Version pinning.** The `ag-ui-protocol` package is pinned; a protocol upgrade is a reviewed
  change with a release note.

## Consequences

- One client implementation serves the browser and integrations; existing AG-UI clients can talk
  to a generated project without custom code.
- The WebSocket event names change. The frontend has no chat screen yet, so the change is made
  before block F builds one; the migration is a note in the release notes for projects that
  wrote their own client.
- Frameworks without an AG-UI adapter need one written in Keelstone; the experimental frameworks
  keep the current format until they have one, and the documentation says so.
- The model name is not sent to clients by default, so a deployment does not disclose its
  provider.
