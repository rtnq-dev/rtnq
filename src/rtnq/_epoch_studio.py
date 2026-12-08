"""Read-only Studio inspection of a captured experimental format-2 journal.

No project import, supplied executable bindings, mutation routes or callback
execution. A new capture is obtained only by restarting the inspector.
"""
from dataclasses import asdict
from html import escape
import json

from .app import App
from ._epoch_execution import _EpochExecution
from .logging import _redact
from .studio import _integer, _param, _query, _summary
from .timeline import HistoryUnavailable
from .web import HTMLResponse, HTTPError, WebAdapter


class EpochStudio:
    def __init__(self, path):
        self._reader = _EpochExecution(path)
        # Only used by WebAdapter for its independent diagnostic logger.
        # Never bind this dummy App to the enrolled database.
        self.web = WebAdapter(App("RTNQ Epoch Inspection"))
        self.web.require_projections()
        self._routes()

    def overview(self, revision=None):
        reader = self._reader
        try:
            state = reader.raw_at(revision=revision)
        except HistoryUnavailable:
            raise HTTPError(404, "Revision unavailable") from None
        start, digest, descriptor = reader._epoch(state.revision)
        legacy = state.revision < reader._enrollment
        return {
            "storage_format": 2, "mode": "INSPECT", "read_only": True,
            "captured_head": reader.revision, "revision": state.revision,
            "enrollment_revision": reader._enrollment,
            "epoch_start_revision": start, "manifest_digest": digest,
            "provenance": "legacy_unverified" if legacy else "declared_manifest",
            "replay_enabled": False,
            "replay_reason": ("Legacy provenance unverified; no executable binding loaded"
                              if legacy else "No executable binding loaded"),
            "models": [{"name": m["name"], "version": m["version"],
                        "fields": [f["name"] for f in m["fields"]],
                        "derived_fields": m["derived_fields"]}
                       for m in descriptor["schema"]["models"]],
            "epochs": [{"start_revision": s, "digest": d}
                       for s, d, _ in reader._epochs],
        }

    def _state(self, revision, model, offset, limit):
        overview = self.overview(revision)
        rows = sorted(self._reader.raw_at(revision=revision).all(model),
                      key=lambda r: (r.model, r.id))
        return {"revision": revision, "total": len(rows), "offset": offset,
                "limit": limit, "records": [_redact(asdict(r))
                                           for r in rows[offset:offset+limit]],
                "manifest_digest": overview["manifest_digest"]}

    def _routes(self):
        @self.web.route("GET", "/api/overview")
        def overview(request):
            _query(request, "revision")
            return self.overview(_integer(request, "revision", self._reader.revision))

        @self.web.route("GET", "/api/state")
        def state(request):
            _query(request, "revision", "model", "offset", "limit")
            return self._state(_integer(request, "revision", self._reader.revision),
                               _param(request, "model") or None,
                               _integer(request, "offset", 0),
                               _integer(request, "limit", 50, 1, 100))

        @self.web.route("GET", "/api/history")
        def history(request):
            _query(request, "before", "limit")
            end = min(_integer(request, "before", self._reader.revision + 1, 1) - 1,
                      self._reader.revision)
            start = max(0, end - _integer(request, "limit", 50, 1, 100))
            items = []
            for commit in reversed(self._reader._root.history(after=start, through=end)):
                epoch_start, digest, _ = self._reader._epoch(commit.revision)
                items.append({**_summary(commit), "epoch_start_revision": epoch_start,
                              "manifest_digest": digest,
                              "legacy_unverified": commit.revision < self._reader._enrollment,
                              "replay_available": False})
            return {"captured_head": self._reader.revision, "items": items,
                    "next_before": start + 1 if start else None}

        @self.web.route("GET", "/")
        def home(request):
            _query(request, "revision", "offset")
            info = self.overview(_integer(request, "revision", self._reader.revision))
            revision = info["revision"]
            offset = _integer(request, "offset", 0)
            state = self._state(revision, None, offset, 50)
            models = "".join(
                "<tr><td>" + escape(m["name"]) + "</td><td>" + escape(m["version"])
                + "</td><td>" + escape(", ".join(m["fields"]))
                + "</td><td>" + escape(", ".join(m["derived_fields"])) + "</td></tr>"
                for m in info["models"])
            records = "".join(
                "<tr><td>" + escape(r["model"]) + "</td><td>" + escape(r["id"])
                + "</td><td><pre>" + escape(json.dumps(r["fields"], ensure_ascii=False))
                + "</pre></td></tr>" for r in state["records"])
            epochs = "".join(
                f'<a class="epoch" href="/?revision={e["start_revision"]}">'
                f'R{e["start_revision"]} · {escape(e["digest"][:12])}</a>'
                for e in info["epochs"])
            links = ""
            if offset:
                links += f'<a href="/?revision={revision}&amp;offset={max(0, offset-50)}">Previous</a> '
            if offset + 50 < state["total"]:
                links += f'<a href="/?revision={revision}&amp;offset={offset+50}">Next</a>'
            return HTMLResponse("""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>RTNQ Studio — Schema Inspector</title>
<style>
:root{color-scheme:dark}*{box-sizing:border-box}body{margin:0;background:#101217;color:#e0e5ed;font:14px system-ui,sans-serif}
main{max-width:1280px;margin:auto;padding:24px}header{border-bottom:1px solid #69502f;padding-bottom:16px}
h1{font-size:24px;margin:8px 0}h2{font-size:16px;margin-top:0}small,p{color:#a6b0c0}
section{background:#171b23;border:1px solid #343a46;border-radius:9px;padding:18px;margin-top:16px;overflow:auto}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:12px}
.metric{padding:12px;border:1px solid #343a46;border-radius:7px;background:#141820}
strong{display:block;font-size:16px;overflow-wrap:anywhere}a{color:#efbf75}a.epoch{display:inline-block;margin:5px 12px 5px 0}
table{width:100%;border-collapse:collapse;text-align:left}td,th{padding:10px;border-bottom:1px solid #343a46}
th{color:#a6b0c0}pre{margin:0;white-space:pre-wrap;overflow-wrap:anywhere}
input,button{font:inherit;padding:7px 10px;color:inherit;background:#141820;border:1px solid #69502f;border-radius:6px}
</style><main><header><small>RTNQ STUDIO / EXPERIMENTAL STORAGE v2</small>
<h1>Schema Inspector <small>· read only</small></h1>
<p>Captured journal. Restart to refresh. No project code or executable bindings are loaded.</p>
</header>""" + f"""
<section><div class="grid">
<div class="metric"><small>Captured head</small><strong>R{info["captured_head"]}</strong></div>
<div class="metric"><small>Selected revision</small><strong>R{revision}</strong></div>
<div class="metric"><small>Schema epoch</small><strong>R{info["epoch_start_revision"]}</strong></div>
<div class="metric"><small>Provenance</small><strong>{escape(info["provenance"])}</strong></div></div>
<p>Manifest: {escape(info["manifest_digest"])}</p>
<p>Replay unavailable: {escape(info["replay_reason"])}</p>
<form method="get" action="/"><label>Revision <input name="revision" type="number" min="0"
max="{info["captured_head"]}" value="{revision}" required></label> <button>Inspect</button></form>
<p>{epochs}</p></section>
<section><h2>Declared models at selected revision</h2>
<table><thead><tr><th>Model</th><th>Version</th><th>Stored fields</th><th>Derived fields (not evaluated)</th></tr></thead>
<tbody>{models}</tbody></table></section>
<section><h2>Recorded state · {state["total"]} records</h2>
<p>Raw post-images, not a typed model projection. Recognized sensitive field names are redacted.</p>
<table><thead><tr><th>Model</th><th>Record ID</th><th>Fields</th></tr></thead>
<tbody>{records}</tbody></table><p>{links}</p></section></main></html>""")

    def serve(self, *, port=8765):
        with self.web.server(port=port) as server:
            print(f"RTNQ Studio Schema Inspector: http://127.0.0.1:{server.server_port}", flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                pass
