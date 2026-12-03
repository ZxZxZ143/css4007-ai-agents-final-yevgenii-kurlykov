# DeskPilot Island — design prototype

Static web mock-up of the desktop "island" UI (roadmap U-02), for agreeing on the design before the
real desktop window is built. No functionality: speech, model answers and approvals are scripted.

Open `index.html` in a browser (no server, no network). The bar at the bottom switches states;
**▶ Демо** plays the whole flow:

1. **Idle** — small pill at the top of the screen. Click it or press `Space`.
2. **Listening** — the island grows, shows a live waveform, a timer and the transcript word by word.
3. **Silence** — after the user stops talking, a ring drains for 2 s, then the island collapses into a
   bubble with a squish and small rising bubbles.
4. **Working** — compact pill with the current step (`web.search`, `browser.navigate`, …).
5. **Answer** — the island expands into a chat panel; the answer streams in, with a collapsible step
   list and a card for the page left open. The history scrolls like a normal chat.
6. **Follow-up** — the mic in the input bar records inline; silence sends the message as a bubble.
7. **Approval** — action-bound card (tool, path, files, voice challenge code, timeout, deny/allow).
8. **Error** — compact red pill with a retry button.

`Esc` collapses the panel back to idle.

Style: strict monochrome dark theme. Flat surfaces in a few greys, white as the only primary accent,
no gradients or glows, small corner radii. Colour carries meaning only: muted red for recording and
errors, muted green for success, Anthropic-style orange (`#d97757`) for warnings and approvals.
Fonts: Google Sans Flex and Google Sans Code from Google Fonts (needs network); offline the stack
falls back to Roboto / Segoe UI and Cascadia Code. All colours are CSS variables in `:root`.
