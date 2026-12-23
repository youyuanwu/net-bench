# RDMA for Rust services

Run `just deck` from the repository root and open <http://127.0.0.1:8000/>.
Use `just deck 8080` for another port. Stop the server with Ctrl+C.
The first run downloads reveal.js 6.0.2 and the bundled plugins' license
notices from the npm registry. The [setup script](../infra/prepare_deck.py)
checks SHA-256 pins on every run and caches the archives in the ignored
`build/deck-cache/`. Subsequent runs work offline. No Node.js, npm client
or PowerPoint installation is needed.

Without `just`, run these commands from the repository root:

```sh
python3 infra/prepare_deck.py
python3 -m http.server --bind 127.0.0.1 --directory build/deck
```

The [launcher](index.html) loads [slides.md](slides.md) over HTTP,
not `file://`. To share an offline copy, run `cp -RL build/deck rdma-deck`
after setup to include the linked sources, runtime and notices. Serve that
copy with the same Python command, replacing `build/deck` with `rdma-deck`.

- **Present:** use the arrow keys to navigate, `Esc` for the overview,
  `F` for full screen and `S` for speaker view.
- **Live results:** *Compare a collection* opens with a five-flavor Azure
  MANA echo comparison. Switch between 64 B and 8 KiB or select throughput,
  client CPU/op or p99 latency. Open a `summary.csv` to replace the example
  locally until reload. The chart skips discovery-only rows and starts at
  the load with the most flavors. Single-rate CPU uses the matched column;
  multiple-rate CPU is observed cost, including missed targets.
- **PDF:** open `http://127.0.0.1:8000/?print-pdf` in Chromium, then print
  to PDF with landscape layout, no margins and background graphics enabled.
- **Edit:** change [slides.md](slides.md) and reload. Separate slides
  with `---` on its own line and put speaker notes after `Note:`. Keep SVGs
  in [diagrams](diagrams/), styling in [theme.css](theme.css) and
  the interactive chart in [results.js](results.js).
