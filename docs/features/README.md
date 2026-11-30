# Features

How `m17bench` behaves, one hub per feature area. Hubs are added with the behaviour they describe.

| Feature | Status |
| ------- | ------ |
| Packet parsing and building (`m17bench.protocol`) | Shipped; no user-facing command yet. Facts: [protocol sources](../reference/protocol-sources.md) |
| [Client link](client-link/README.md) (`m17bench.links`) | Shipped as a library; listen-only reflector link with keep-alive, relink and disconnect |
| [Capture](capture/README.md) (`m17bench capture`, `m17bench.store`) | Shipped; foreground listen-only capture, recording store, `report`/`recordings` (through the daemon when it runs), `.m17s` import, retention by age and size |
| [Daemon](daemon/README.md) (`m17bench serve`, `m17bench.daemon`, `m17bench.server`) | Shipped; one process for every link, capture on/off, the HTTP API with token auth and Server-Sent Events, on 127.0.0.1 or one [LAN address](lan-access/README.md); CLI client `status`, `link`, `capture on/off`, `wait`, `watch` |
| [LAN access](lan-access/README.md) (`serve --lan`, `m17bench token`/`pair`/`tls`, `m17bench.tls`) | Shipped; one private LAN address, HTTPS by default with the bench's own name-constrained CA, token rotation, pairing link and QR |
| [Public URL](public-access/README.md) (`http.public_url`) | Shipped, off by default; the web view's public address behind Cloudflare Access and a reverse proxy: cookie only, a route allow-list, arming and sending from it only with `http.public_allow_transmit` |
| [Web view](web/README.md) (`web/`, `GET /`, `GET /api/ws`) | Shipped in part: the shell, TX band, Live screen (links, streams as they arrive, recent activity), Library (recordings with filters) and Recording (audio, frame strip, LSD, timing, label, delete) on desktop and phone, under any base path; more screens follow |
| [Codecs](codecs/README.md) (`m17bench.codec`) | Shipped; c2fx CLI and optional libcodec2 backends, a WAV per recording, `decoders`/`decode`/`compare`/`reanalyse` |
| [Clips](clips/README.md) (`m17bench clip`, `m17bench.store.clips`) | Shipped; clips from WAV, `.c2`, `.bin`, recordings and four built-ins, stored by content, `clip add`/`ls`/`preview`; sent with `m17bench send` |
| [Transmit](transmit/README.md) (`m17bench.tx`) | Shipped; the one transmit gate with its interlocks (callsign, arming, public targets, busy module, length, spacing, duty, one sender, linked target), `arm`/`disarm`/`stop`, `m17bench send` and `POST /api/sends`, self recordings. Read [on the air](../guide/on-air.md) first |
| [Delayed echo](echo/README.md) (`m17bench echo`, `m17bench.tx.echo`) | Shipped; replays your own streams a few seconds after they end, as ordinary sends through the guard; off at every start, `echo on`/`off`/`set` and `PUT /api/echo` |
