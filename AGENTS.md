# Demo screenshot

`docs/screenshot.png` is rendered from synthetic data in `docs/demo/snapshot.json` and `docs/demo/history.json`. Do not use the live archive.

1. Put the snapshot in a separate archive as `2026-06-20/060000.json.gz`.
2. Mock evcc: `/api/state` returns `{"result":{"evopt": <optimizerPlan>}}`. `/api/history/energy` returns `{"result": <history>}` limited to the requested `from`/`to`.
3. Run the service against that mock and archive, then open `/?snapshot=2026-06-20/060000.json.gz` in the light theme.
4. Capture a full-page desktop screenshot, about 1440 px wide at 2x, and save it as `docs/screenshot.png`.

# Releases

Usually just iterate. When a work package seems done, nudge the user to cut a new release. They may decline, so release only after the user confirms.

When releasing, put the change and the release in one commit. The commit message says it is a tag and what kind of change it is, for example `Tag patch: ...`. Always bump `VERSION` and add the matching `v` tag.

# OpenAPI

When the HTTP API changes, update the OpenAPI YAML (`openapi.yaml`) in the same change.
