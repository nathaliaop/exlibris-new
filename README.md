# Exlibris

Everything you mark while reading in **KOReader** on a Kindle, sent home and sorted by itself:

- words go to your flashcards,
- quotes and notes go to your **Obsidian** vault as Markdown,
- and, if you use it, each book goes to your media diary, with how far you are in it.

It runs on a small server at home. The Kindle only talks to that server, over your own Wi-Fi, and never turns Wi-Fi on by itself.

```mermaid
flowchart LR
  K["Kindle with KOReader"] -->|WebDAV| W["webdav"]
  W --> V["vocab-sync"] --> A["Flashcard app (nook)"]
  W --> H["highlights-sync"] --> O["Obsidian vault"]
  H <-->|optional| S["Media diary (shelf)"]
```

Two names come up in the code. **nook** is a personal flashcard app; any app that follows [this API](docs/APP_API_SPEC.md) can take its place. **shelf** is a personal media diary, and is optional: without it, quotes go straight from the Kindle to Obsidian.

- [What you need](#what-you-need)
- [Set up the server](#set-up-the-server)
- [Set up the Kindle](#set-up-the-kindle)
- [Marking while you read](#marking-while-you-read)
- [How it works](#how-it-works)
- [Settings](#settings)
- [Commands](#commands)
- [When something does not arrive](#when-something-does-not-arrive)
- [Development](#development)

## What you need

- A jailbroken Kindle with [KOReader](https://koreader.rocks), or any other device that runs KOReader.
- A computer that stays on, with Docker and Docker Compose.
- An Obsidian vault in a folder on that computer (kept in step with your other devices by Syncthing, for example).
- A flashcard app with [two endpoints](docs/APP_API_SPEC.md), if you want the words.

## Set up the server

1. Copy the example settings:

   ```bash
   cp .env.example .env
   cp infra/webdav/config.yml.example infra/webdav/config.yml
   ```

2. In `infra/webdav/config.yml`, choose a strong password. The file says how to store it encrypted.
3. In `.env`, fill in `OBSIDIAN_VAULT_PATH`, and `APP_API_URL` and `APP_API_TOKEN` for your flashcard app. The rest can stay as it is.
4. Start it, and check that all three services are running:

   ```bash
   docker compose up -d --build
   docker compose ps
   ```

> **Keep it at home.** KOReader sends the WebDAV password with every request. Use it on your own network or a VPN such as Tailscale or WireGuard. If you open it to the internet, put it behind HTTPS.

## Set up the Kindle

1. **Copy the files.** Connect the Kindle by USB, then copy:

   | From this repository | To the Kindle |
   |---|---|
   | `kindle/vocabautosync.koplugin/` | `koreader/plugins/` |
   | `kindle/highlightsautosync.koplugin/` | `koreader/plugins/` |
   | `patches/2-nook-highlight-menu.lua` | `koreader/patches/` (create the folder if it is missing) |

2. **Restart KOReader:** **☰ → Exit → Restart KOReader**.
3. **Add your server:** **Tools → Cloud storage → + → WebDAV**. The address is `http://<server-ip>:17562/`, with the user and password from `infra/webdav/config.yml`. Open it and create a folder named `koreader`.
4. **Turn on the vocabulary sync:** **Search → Vocabulary builder → ☰ → Cloud sync**, choose the `koreader` folder, and tap **Sync now** once.
5. **Send what you read before:** **Tools → Highlights autosync → Sync all books in history now**.

<details>
<summary>Copying over Wi-Fi instead of USB</summary>

Turn on **⚙ → Network → SSH server** on the Kindle, run this, and turn it off again:

```bash
scp -P 2222 -r kindle/vocabautosync.koplugin kindle/highlightsautosync.koplugin root@<kindle-ip>:/mnt/us/koreader/plugins/
ssh -p 2222 root@<kindle-ip> 'mkdir -p /mnt/us/koreader/patches'
scp -P 2222 patches/2-nook-highlight-menu.lua root@<kindle-ip>:/mnt/us/koreader/patches/
```

</details>

## Marking while you read

Select some text, and the patch shows five buttons:

| Button | What it is for | Where it goes |
|---|---|---|
| **Nook** | a word or an expression to learn | your flashcards |
| **Quote** | a passage worth keeping | the note of the book in Obsidian |
| **Note** | the same, with a thought of yours | the note of the book in Obsidian |
| **Rabbit Hole** | something to look up later | `_rabbit_hole.md`, one checklist for every book |
| **Translate** | KOReader's own translation | nowhere |

Words you look up in the dictionary go to KOReader's Vocabulary builder, and from there to your flashcards.

If you are offline, the plugins remember what changed and send it the next time Wi-Fi connects.

## How it works

### Words: `vocab-sync`

It reads KOReader's `vocabulary_builder.sqlite3` and the words marked with **Nook**, and tells your flashcard app what was added, changed or removed. Every request can be repeated safely. While the app is away, changes wait in a queue on disk and are tried again.

With the OPDS catalog of a Grimmory library set, it also tells the app the language of each book.

### Quotes: `highlights-sync`

It writes one note for each book, by chapter, with the author, pages, dates, status and reading time as properties. All it writes stays between two markers:

```markdown
<!-- exlibris:highlights:start -->
...
<!-- exlibris:highlights:end -->
```

Whatever you write outside them is yours and is never touched.

### With shelf

Set `SHELF_API_URL` and `SHELF_API_TOKEN`, and each book is also sent to shelf as it changes. From then on, quotes are written, corrected and removed in shelf, and the notes are a copy to read.

- It asks shelf for news every half hour, and right after sending a book.
- A note that follows shelf has a `shelf_id` property. To give its quotes back to KOReader, turn shelf off and delete that line.
- Before the first change to a note, and whenever many quotes would go at once, a copy is kept in `.exlibris/` in the vault.
- If shelf is away, or suddenly has nothing, no quote is taken out.

## Settings

All of them go in `.env`.

| Name | Default | What it is |
|---|---|---|
| `OBSIDIAN_VAULT_PATH` | required | the folder of your vault on the server |
| `HIGHLIGHTS_SUBDIR` | `Exlibris` | the folder for the notes, inside the vault |
| `APP_API_URL` | required for words | the address of your flashcard app's API |
| `APP_API_TOKEN` | required for words | its token |
| `APP_AUTH_HEADER` | `Authorization` | any other name sends the token bare, as in `X-API-Key` |
| `SHELF_API_URL`, `SHELF_API_TOKEN` | empty | turns shelf on |
| `GRIMMORY_OPDS_URL`, `_USERNAME`, `_PASSWORD` | empty | the catalog to learn each book's language from |
| `POLL_INTERVAL_SECONDS` | `60` | how often `vocab-sync` looks for changes |
| `RETRY_INTERVAL_SECONDS` | `300` | how long it waits after a failure |
| `LOG_LEVEL` | `INFO` | `DEBUG` says more |
| `WEBDAV_PORT` | `17562` | the port the Kindle connects to |
| `WEBDAV_CONFIG_PATH` | `./infra/webdav/config.yml` | the WebDAV settings |
| `WEBDAV_DATA_PATH` | a Docker volume | a folder, if you want to see the files yourself |
| `VOCAB_SYNC_STATE_PATH` | a Docker volume | where the queue is kept; a folder must belong to user `10001` |

## Commands

```bash
# Words: one pass now, what is waiting, or everything KOReader has
docker compose exec vocab-sync python -m vocab_sync once
docker compose exec vocab-sync python -m vocab_sync status
docker compose exec vocab-sync python -m vocab_sync dump --format csv

# Quotes: one pass now
docker compose exec highlights-sync python -m highlights_sync once

# Quotes from before KOReader: copy "My Clippings.txt" from the Kindle, then
docker compose cp "My Clippings.txt" highlights-sync:/tmp/clippings.txt
docker compose exec highlights-sync python -m highlights_sync import-clippings /tmp/clippings.txt
```

The Kindle stops copying text into `My Clippings.txt` after a share of each book. Those passages come out with a message about the clipping limit in the place of the text.

## When something does not arrive

1. **See what the services say:** `docker compose logs --tail 50 vocab-sync highlights-sync`.
2. **See if the Kindle sent it:** on the Kindle, connect Wi-Fi and use **Tools → Highlights autosync → Sync current book now**. It says what is wrong if it cannot.
3. **The Kindle cannot connect:** check the port (`17562`), and that both are on the same network.
4. **Words wait forever:** `vocab_sync status` counts them. A `401` in the log means the token is wrong.
5. **A correction in a note disappeared:** quotes between the markers are written again each time. Write outside them, or correct the quote in KOReader (or in shelf, if you use it).

## Development

```text
kindle/            KOReader plugins that send words and highlights
patches/           KOReader patch with the five buttons
services/
  vocab-sync/      words → flashcard app
  highlights-sync/ highlights → Obsidian and shelf
infra/webdav/      example settings for the WebDAV server
docs/              the flashcard app's API
```

```bash
python3 -m venv .venv && source .venv/bin/activate
for service in vocab-sync highlights-sync; do
  (cd services/$service && pip install -r requirements.txt -r requirements-dev.txt && pytest -q)
done
```

## License

[MIT](LICENSE)
