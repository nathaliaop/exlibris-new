--[[--
Automatically uploads book highlights and notes as JSON to your Exlibris WebDAV
server so `highlights-sync` can render them into Obsidian Markdown notes, and pass
each book, with how far you are in it, on to shelf.

Design notes:
- Reuses the WebDAV server already configured in Vocabulary Builder Cloud Sync
  (`vocabulary_builder.server` in G_reader_settings), uploading to
  `<base>/<folder>/highlights/<book_id>.json`.
- Passive Wi-Fi only: never turns Wi-Fi on. Queues changed book paths in
  G_reader_settings and flushes automatically on `NetworkConnected`.
--]]

local DataStorage = require("datastorage")
local DocSettings = require("docsettings")
local InfoMessage = require("ui/widget/infomessage")
local NetworkMgr = require("ui/network/manager")
local ReadHistory = require("readhistory")
local UIManager = require("ui/uimanager")
local WidgetContainer = require("ui/widget/container/widgetcontainer")
local http = require("socket.http")
local https = require("ssl.https")
local lfs = require("libs/libkoreader-lfs")
local logger = require("logger")
local ltn12 = require("ltn12")
local mime = require("mime")
local rapidjson = require("rapidjson")
local sha2 = require("ffi/sha2")
local _ = require("gettext")
local T = require("ffi/util").template

local DEFAULT_DEBOUNCE_SECONDS = 20
local CACHE_DIR = DataStorage:getSettingsDir() .. "/highlightsautosync_cache"
local STATS_DB_PATH = DataStorage:getSettingsDir() .. "/statistics.sqlite3"

local HighlightsAutoSync = WidgetContainer:extend{
    name = "highlightsautosync",
    is_doc_only = false,
}

local function rtrimSlashes(s)
    return (s or ""):gsub("/+$", "")
end

local function trimSlashes(s)
    return (s or ""):gsub("^/+", ""):gsub("/+$", "")
end

local function getWebDavServer()
    local vb = G_reader_settings:readSetting("vocabulary_builder")
    if type(vb) == "table" and type(vb.server) == "table" and vb.server.address then
        return vb.server
    end
    return nil
end

local function buildHighlightsBaseUrl(server)
    local base = rtrimSlashes(server.address)
    local folder = trimSlashes(server.url or "")
    if folder ~= "" then
        return base .. "/" .. folder .. "/highlights"
    end
    return base .. "/highlights"
end

local function webdavRequest(method, url, server, body, content_type)
    local headers = {}
    if server.username and server.username ~= "" then
        headers["Authorization"] = "Basic " .. mime.b64(server.username .. ":" .. (server.password or ""))
    end
    local req = {
        url = url,
        method = method,
        headers = headers,
        sink = ltn12.sink.null(),
    }
    if body then
        headers["Content-Type"] = content_type or "application/json; charset=utf-8"
        headers["Content-Length"] = tostring(#body)
        req.source = ltn12.source.string(body)
    end
    local requester = url:match("^https://") and https.request or http.request
    local ok, code = requester(req)
    if not ok then
        return false, tostring(code or "network error")
    end
    local num = tonumber(code) or 0
    return num >= 200 and num < 300, num
end

local function extractHighlightsFromAnnotations(annotations, document)
    local items = {}
    if type(annotations) ~= "table" then
        return items
    end
    for _, item in ipairs(annotations) do
        if type(item) == "table" and item.drawer and item.text and item.text ~= "" then
            local prev_context, next_context = nil, nil
            if document and document.getSelectedWordContext and item.pos0 and item.pos1 and item.drawer == "underscore" then
                local ok, prev_c, next_c = pcall(
                    document.getSelectedWordContext,
                    document,
                    item.text,
                    15,
                    item.pos0,
                    item.pos1,
                    true
                )
                if ok then
                    prev_context = prev_c
                    next_context = next_c
                end
            end
            table.insert(items, {
                text = item.text,
                note = item.note,
                chapter = item.chapter,
                page = item.pageref or item.pageno,
                datetime = item.datetime,
                color = item.color,
                drawer = item.drawer,
                prev_context = prev_context,
                next_context = next_context,
            })
        end
    end
    return items
end

local function bookIdForFile(doc_file)
    return sha2.sha256(doc_file):sub(1, 24)
end

local function cachePathForBook(book_id)
    return CACHE_DIR .. "/" .. book_id .. ".json"
end

local function writeSnapshot(book_id, encoded)
    if not lfs.attributes(CACHE_DIR, "mode") then
        lfs.mkdir(CACHE_DIR)
    end
    local path = cachePathForBook(book_id)
    local tmp_path = path .. ".tmp"
    local fh, err = io.open(tmp_path, "wb")
    if not fh then
        return false, err
    end
    fh:write(encoded)
    fh:close()
    local ok, rename_err = os.rename(tmp_path, path)
    if not ok then
        os.remove(tmp_path)
        return false, rename_err
    end
    return true
end

local function readSnapshot(book_id)
    local fh = io.open(cachePathForBook(book_id), "rb")
    if not fh then
        return nil
    end
    local data = fh:read("*a")
    fh:close()
    if not data or data == "" then
        return nil
    end
    return data
end

local function removeSnapshot(book_id)
    os.remove(cachePathForBook(book_id))
end

local function queryReadingStats(md5, title)
    if not lfs.attributes(STATS_DB_PATH, "mode") then
        return nil, nil, nil, nil
    end
    local ok_sq3, SQ3 = pcall(require, "lua-ljsqlite3/init")
    if not ok_sq3 or not SQ3 then
        return nil, nil, nil, nil
    end
    local min_ts, max_ts, pages, total_read_time = nil, nil, nil, nil
    pcall(function()
        local conn = SQ3.open(STATS_DB_PATH, "ro")
        if not conn then
            return
        end
        local function runQuery(sql, param)
            local stmt = conn:prepare(sql)
            if not stmt then
                return nil, nil, nil, nil
            end
            local row = stmt:reset():bind(param):step()
            stmt:close()
            if row then
                return tonumber(row[1]), tonumber(row[2]), tonumber(row[3]), tonumber(row[4])
            end
            return nil, nil, nil, nil
        end

        if md5 and md5 ~= "" then
            min_ts, max_ts, pages, total_read_time = runQuery(
                "SELECT MIN(p.start_time), MAX(p.start_time), b.pages, b.total_read_time "
                    .. "FROM book b LEFT JOIN page_stat_data p ON b.id = p.id_book "
                    .. "WHERE b.md5 = ? GROUP BY b.id",
                md5
            )
        end
        if (not min_ts or min_ts == 0) and (not pages or pages == 0) and title and title ~= "" then
            min_ts, max_ts, pages, total_read_time = runQuery(
                "SELECT MIN(p.start_time), MAX(p.start_time), b.pages, b.total_read_time "
                    .. "FROM book b LEFT JOIN page_stat_data p ON b.id = p.id_book "
                    .. "WHERE b.title = ? GROUP BY b.id",
                title
            )
        end
        conn:close()
    end)
    if min_ts and min_ts <= 0 then
        min_ts = nil
    end
    if max_ts and max_ts <= 0 then
        max_ts = nil
    end
    if pages and pages <= 0 then
        pages = nil
    end
    if total_read_time and total_read_time <= 0 then
        total_read_time = nil
    end
    return min_ts, max_ts, pages, total_read_time
end

-- How far into the open book you are, from 0 to 1. The sidecar file only learns this after the book is closed.
local function livePercent(ui)
    local view = ui and (ui.rolling or ui.paging)
    if not view or type(view.getLastPercent) ~= "function" then
        return nil
    end
    local ok, pct = pcall(view.getLastPercent, view)
    return ok and tonumber(pct) or nil
end

local function formatLocalTime(ts)
    return ts and os.date("%Y-%m-%d %H:%M:%S", ts) or nil
end

local function buildBookPayloadFromFile(doc_file, ui_doc_props, ui_annotations, ui_document, ui)
    -- An open book's settings are fresher than the ones on disk.
    local ds = ui and ui.doc_settings or DocSettings:open(doc_file)
    local props = ui_doc_props or ds:readSetting("doc_props") or {}
    local annotations = ui_annotations or ds:readSetting("annotations") or {}
    local highlights = extractHighlightsFromAnnotations(annotations, ui_document)

    local title = props.title
    if not title or title == "" then
        title = doc_file:match("([^/]+)$") or doc_file
        title = title:gsub("%.[^%.]+$", "")
    end

    local summary = ds:readSetting("summary")
    local percent = livePercent(ui) or tonumber(ds:readSetting("percent_finished"))
    if percent then
        percent = math.max(0, math.min(1, percent))
    end
    local status = type(summary) == "table" and summary.status or nil
    if not status or status == "" then
        status = (percent or 0) >= 0.99 and "complete" or "reading"
    end

    local md5 = ds:readSetting("partial_md5_checksum")
    local min_ts, max_ts, stats_pages, total_read_time = queryReadingStats(md5, title)
    local started_at = formatLocalTime(min_ts)

    local pages = stats_pages or tonumber(ds:readSetting("doc_pages"))
    if (not pages or pages <= 0) and ui_document and type(ui_document.getPageCount) == "function" then
        local ok_p, count = pcall(ui_document.getPageCount, ui_document)
        if ok_p and tonumber(count) and tonumber(count) > 0 then
            pages = tonumber(count)
        end
    end
    if pages and pages <= 0 then
        pages = nil
    end

    local finished_at = nil
    if status == "complete" then
        if type(summary) == "table" and type(summary.modified) == "string" and summary.modified ~= "" then
            finished_at = summary.modified
        elseif max_ts then
            finished_at = formatLocalTime(max_ts)
        end
    end

    local book_id = bookIdForFile(doc_file)
    return book_id, {
        book_id = book_id,
        title = title,
        author = props.authors,
        year = props.year or props.published or props.date,
        language = props.language,
        keywords = props.keywords,
        pages = pages,
        status = status,
        percent_finished = percent,
        started_at = started_at,
        finished_at = finished_at,
        last_read_at = formatLocalTime(max_ts),
        reading_time_seconds = total_read_time,
        updated_at = os.date("!%Y-%m-%dT%H:%M:%SZ"),
        highlights = highlights,
    }
end

-- The statistics plugin may write down the last session only after the snapshot was taken.
local function refreshStats(encoded, doc_file)
    local ok, fresh = pcall(function()
        local payload = rapidjson.decode(encoded)
        local md5 = DocSettings:open(doc_file):readSetting("partial_md5_checksum")
        local min_ts, max_ts, _pages, total_read_time = queryReadingStats(md5, payload.title)
        payload.started_at = formatLocalTime(min_ts) or payload.started_at
        payload.last_read_at = formatLocalTime(max_ts) or payload.last_read_at
        payload.reading_time_seconds = total_read_time or payload.reading_time_seconds
        return rapidjson.encode(payload)
    end)
    return ok and fresh or encoded
end

function HighlightsAutoSync:init()
    self.enabled = G_reader_settings:readSetting("highlightsautosync_enabled")
    if self.enabled == nil then
        self.enabled = true
    end
    self.queue = G_reader_settings:readSetting("highlightsautosync_queue") or {}
    self.last_sync = G_reader_settings:readSetting("highlightsautosync_last_sync")
    self.last_note = nil
    self.syncing = false
    self.pending_task = nil
    self.dir_created = false

    self.ui.menu:registerToMainMenu(self)

    if self.enabled and self:_queueSize() > 0 and NetworkMgr:isOnline() then
        self:_scheduleFlush(3)
    end
end

function HighlightsAutoSync:_queueSize()
    local n = 0
    for _ in pairs(self.queue) do
        n = n + 1
    end
    return n
end

function HighlightsAutoSync:_saveQueue()
    G_reader_settings:saveSetting("highlightsautosync_queue", self.queue)
    if type(G_reader_settings.flush) == "function" then
        G_reader_settings:flush()
    end
end

function HighlightsAutoSync:_snapshotCurrentBook()
    local doc_file = self.ui and self.ui.document and self.ui.document.file
    if not doc_file then
        return
    end
    local ui_props = self.ui.doc_props
    local ui_doc = self.ui.document
    local ui_annots = self.ui.annotation and self.ui.annotation.annotations or nil

    local ok, err = pcall(function()
        local book_id, payload = buildBookPayloadFromFile(doc_file, ui_props, ui_annots, ui_doc, self.ui)
        local encoded = rapidjson.encode(payload)
        local wrote, write_err = writeSnapshot(book_id, encoded)
        if not wrote then
            logger.warn("HighlightsAutoSync: failed to cache snapshot:", write_err)
        end
    end)
    if not ok then
        logger.warn("HighlightsAutoSync: snapshot error:", err)
    end
end

function HighlightsAutoSync:_enqueueCurrentBook(delay_seconds)
    if not self.enabled then
        return
    end
    local doc_file = self.ui and self.ui.document and self.ui.document.file
    if not doc_file then
        return
    end
    self:_snapshotCurrentBook()
    self.queue[doc_file] = true
    self:_saveQueue()
    self:_scheduleFlush(delay_seconds or DEFAULT_DEBOUNCE_SECONDS)
end

function HighlightsAutoSync:_scheduleFlush(delay_seconds)
    if not self.enabled or self:_queueSize() == 0 then
        return
    end
    if not NetworkMgr:isOnline() then
        self.last_note = _("waiting for Wi-Fi")
        return
    end
    if self.pending_task then
        UIManager:unschedule(self.pending_task)
    end
    self.pending_task = function()
        self.pending_task = nil
        self:_flushQueue(false)
    end
    UIManager:scheduleIn(delay_seconds or DEFAULT_DEBOUNCE_SECONDS, self.pending_task)
end

function HighlightsAutoSync:_ensureRemoteDir(server)
    if self.dir_created then
        return true
    end
    local base_url = buildHighlightsBaseUrl(server)
    local ok, code = webdavRequest("MKCOL", base_url, server)
    -- 201 Created or 405 Method Not Allowed (already exists) are both fine.
    if ok or code == 405 or code == 301 then
        self.dir_created = true
        return true
    end
    return false, tostring(code)
end

function HighlightsAutoSync:_uploadBook(server, doc_file)
    local book_id = bookIdForFile(doc_file)
    local encoded = nil

    if self.ui and self.ui.document and self.ui.document.file == doc_file then
        local ui_props = self.ui.doc_props
        local ui_doc = self.ui.document
        local ui_annots = self.ui.annotation and self.ui.annotation.annotations or nil
        local payload
        book_id, payload = buildBookPayloadFromFile(doc_file, ui_props, ui_annots, ui_doc, self.ui)
        encoded = rapidjson.encode(payload)
    else
        encoded = readSnapshot(book_id)
        if encoded then
            encoded = refreshStats(encoded, doc_file)
        else
            local payload
            book_id, payload = buildBookPayloadFromFile(doc_file, nil, nil, nil)
            encoded = rapidjson.encode(payload)
        end
    end

    local url = buildHighlightsBaseUrl(server) .. "/" .. book_id .. ".json"
    local ok, code = webdavRequest("PUT", url, server, encoded, "application/json; charset=utf-8")
    if ok then
        removeSnapshot(book_id)
    end
    return ok, code
end

function HighlightsAutoSync:_flushQueue(interactive)
    if (not self.enabled and not interactive) or self.syncing then
        return
    end
    local server = getWebDavServer()
    if not server then
        self.last_note = _("WebDAV not configured")
        if interactive then
            UIManager:show(InfoMessage:new{
                text = _("Highlights autosync: configure Vocabulary Builder → Cloud sync (WebDAV) first."),
            })
        end
        return
    end
    if not NetworkMgr:isOnline() then
        self.last_note = _("waiting for Wi-Fi")
        if interactive then
            UIManager:show(InfoMessage:new{
                text = _("Highlights autosync: Wi-Fi is off. Changes are queued until Wi-Fi connects."),
            })
        end
        return
    end

    self.syncing = true
    local ok_dir, dir_err = self:_ensureRemoteDir(server)
    if not ok_dir then
        self.syncing = false
        self.last_note = "MKCOL failed: " .. tostring(dir_err)
        logger.warn("HighlightsAutoSync:", self.last_note)
        return
    end

    local uploaded = 0
    local failed = 0
    local last_err = nil
    local files = {}
    for f in pairs(self.queue) do
        table.insert(files, f)
    end

    for _, doc_file in ipairs(files) do
        local ok, res, code = pcall(function()
            return self:_uploadBook(server, doc_file)
        end)
        if ok and res then
            self.queue[doc_file] = nil
            uploaded = uploaded + 1
        else
            failed = failed + 1
            last_err = not ok and tostring(res) or ("HTTP " .. tostring(code))
            logger.warn("HighlightsAutoSync: upload failed for", doc_file, last_err)
        end
    end

    self:_saveQueue()
    self.syncing = false

    if failed == 0 then
        self.last_sync = os.time()
        self.last_note = nil
        G_reader_settings:saveSetting("highlightsautosync_last_sync", self.last_sync)
        if interactive then
            UIManager:show(InfoMessage:new{
                text = T(_("Highlights synced (%1 book(s))."), uploaded),
            })
        end
    else
        self.last_note = last_err
        if interactive then
            UIManager:show(InfoMessage:new{
                text = T(_("Highlights sync: %1 ok, %2 failed (%3)."), uploaded, failed, last_err or ""),
            })
        end
    end
end

function HighlightsAutoSync:_syncAllHistory()
    local server = getWebDavServer()
    if not server then
        UIManager:show(InfoMessage:new{
            text = _("Highlights autosync: configure Vocabulary Builder → Cloud sync (WebDAV) first."),
        })
        return
    end
    local count = 0
    for _, item in ipairs(ReadHistory.hist or {}) do
        if item.file and DocSettings:hasSidecarFile(item.file) then
            self.queue[item.file] = true
            count = count + 1
        end
    end
    self:_saveQueue()
    if count == 0 then
        UIManager:show(InfoMessage:new{
            text = _("No books found in reading history."),
        })
        return
    end
    self:_flushQueue(true)
end

-- Event hooks -----------------------------------------------------------------

function HighlightsAutoSync:onAnnotationModified()
    self:_enqueueCurrentBook(DEFAULT_DEBOUNCE_SECONDS)
end

function HighlightsAutoSync:onCloseDocument()
    local doc_file = self.ui and self.ui.document and self.ui.document.file
    if doc_file then
        self:_enqueueCurrentBook(2)
    end
end

function HighlightsAutoSync:onNetworkConnected()
    if self.enabled and self:_queueSize() > 0 then
        self:_scheduleFlush(1)
    end
end

function HighlightsAutoSync:onResume()
    if self.enabled and self:_queueSize() > 0 then
        self:_scheduleFlush(3)
    end
end

-- Menu ------------------------------------------------------------------------

function HighlightsAutoSync:addToMainMenu(menu_items)
    menu_items.highlightsautosync = {
        text = _("Highlights autosync"),
        sorting_hint = "tools",
        sub_item_table = {
            {
                text = _("Enable autosync"),
                checked_func = function() return self.enabled end,
                callback = function()
                    self.enabled = not self.enabled
                    G_reader_settings:saveSetting("highlightsautosync_enabled", self.enabled)
                    if self.enabled and self:_queueSize() > 0 then
                        self:_scheduleFlush(3)
                    end
                end,
            },
            {
                text = _("Sync current book now"),
                enabled_func = function()
                    return self.ui and self.ui.document and self.ui.document.file ~= nil
                end,
                callback = function()
                    local doc_file = self.ui.document.file
                    self:_snapshotCurrentBook()
                    self.queue[doc_file] = true
                    self:_saveQueue()
                    self:_flushQueue(true)
                end,
            },
            {
                text = _("Sync all books in history now"),
                callback = function()
                    self:_syncAllHistory()
                end,
            },
            {
                text_func = function()
                    local pending = self:_queueSize()
                    local status = pending > 0 and T(_("%1 book(s) pending"), pending) or _("up to date")
                    if self.last_note then
                        status = status .. " - " .. self.last_note
                    end
                    local when = self.last_sync and os.date("%Y-%m-%d %H:%M", self.last_sync) or _("never")
                    return T(_("Status: %1 (last: %2)"), status, when)
                end,
                enabled = false,
            },
        },
    }
end

return HighlightsAutoSync
