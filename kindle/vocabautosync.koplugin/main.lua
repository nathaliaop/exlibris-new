--[[--
Automatically triggers KOReader's built-in Vocabulary Builder Cloud Sync
whenever `vocabulary_builder.sqlite3` changes (word added, updated, or removed).

Design notes:
- Passive Wi-Fi only: never enables Wi-Fi (saves battery). When offline, marks
  a persistent dirty flag and flushes automatically on `NetworkConnected`.
- Uses KOReader's silent `SyncVocabBuilder` event when available (KOReader
  2026.05+), and falls back to `self.ui.cloudstorage:sync(...)` on older
  KOReader releases so it works across versions.
--]]

local DataStorage = require("datastorage")
local Event = require("ui/event")
local InfoMessage = require("ui/widget/infomessage")
local NetworkMgr = require("ui/network/manager")
local SpinWidget = require("ui/widget/spinwidget")
local UIManager = require("ui/uimanager")
local WidgetContainer = require("ui/widget/container/widgetcontainer")
local lfs = require("libs/libkoreader-lfs")
local logger = require("logger")
local _ = require("gettext")
local T = require("ffi/util").template

local DB_PATH = DataStorage:getSettingsDir() .. "/vocabulary_builder.sqlite3"
local PERIODIC_CHECK_SECONDS = 300
local DEFAULT_DEBOUNCE_SECONDS = 20

local VocabAutoSync = WidgetContainer:extend{
    name = "vocabautosync",
    is_doc_only = false,
}

local function fileSignature(path)
    local attr = lfs.attributes(path)
    if not attr then
        return "0:0"
    end
    return string.format("%s:%s", tostring(attr.size or 0), tostring(attr.modification or 0))
end

local function computeFingerprint()
    return fileSignature(DB_PATH) .. "|" .. fileSignature(DB_PATH .. "-wal")
end

local function getVocabBuilderServer()
    local vb_settings = G_reader_settings:readSetting("vocabulary_builder")
    if type(vb_settings) == "table" and vb_settings.server ~= nil then
        return vb_settings.server
    end
    return nil
end

function VocabAutoSync:init()
    self.enabled = G_reader_settings:readSetting("vocabautosync_enabled")
    if self.enabled == nil then
        self.enabled = true
    end
    self.debounce_seconds = G_reader_settings:readSetting("vocabautosync_debounce") or DEFAULT_DEBOUNCE_SECONDS
    self.dirty = G_reader_settings:isTrue("vocabautosync_dirty")
    self.last_fp = G_reader_settings:readSetting("vocabautosync_last_fp")
    self.last_sync = G_reader_settings:readSetting("vocabautosync_last_sync")
    self.last_note = nil
    self.syncing = false
    self.pending_task = nil

    if not self.last_fp then
        self.last_fp = computeFingerprint()
        G_reader_settings:saveSetting("vocabautosync_last_fp", self.last_fp)
    end

    self.ui.menu:registerToMainMenu(self)
    self:_schedulePeriodicCheck()

    -- If changes were queued before a restart and we're already online, flush soon.
    if self.enabled and self.dirty and NetworkMgr:isOnline() then
        self:_scheduleSync(3)
    end
end

function VocabAutoSync:isCloudSyncConfigured()
    return getVocabBuilderServer() ~= nil
end

function VocabAutoSync:_setDirty(flag)
    self.dirty = flag and true or false
    G_reader_settings:saveSetting("vocabautosync_dirty", self.dirty)
end

function VocabAutoSync:_updateFingerprint()
    self.last_fp = computeFingerprint()
    G_reader_settings:saveSetting("vocabautosync_last_fp", self.last_fp)
end

function VocabAutoSync:_checkForChanges(delay_seconds)
    if not self.enabled then
        return
    end
    local current_fp = computeFingerprint()
    if current_fp ~= self.last_fp then
        logger.dbg("VocabAutoSync: DB fingerprint changed")
        self:_setDirty(true)
    end
    if self.dirty then
        self:_scheduleSync(delay_seconds or self.debounce_seconds)
    end
end

function VocabAutoSync:_cancelScheduledSync()
    if self.pending_task then
        UIManager:unschedule(self.pending_task)
        self.pending_task = nil
    end
end

function VocabAutoSync:_scheduleSync(delay_seconds)
    if not self.enabled or not self.dirty then
        return
    end
    if not NetworkMgr:isOnline() then
        self.last_note = _("waiting for Wi-Fi")
        logger.dbg("VocabAutoSync: offline, keeping dirty flag until Wi-Fi connects")
        return
    end
    self:_cancelScheduledSync()
    self.pending_task = function()
        self.pending_task = nil
        self:_performSync(false)
    end
    UIManager:scheduleIn(delay_seconds or self.debounce_seconds, self.pending_task)
end

function VocabAutoSync:_runCloudSync(server, interactive)
    -- 1. Prefer KOReader's built-in SyncVocabBuilder event (available in 2026.05+).
    -- Bare event (no arg) requests a silent sync; arg=true shows user feedback.
    local handled = self.ui:handleEvent(Event:new("SyncVocabBuilder", interactive and true or nil))
    if handled then
        return true
    end

    -- Load VocabBuilder's DB.onSync merger for pre-2026.05 fallbacks.
    local ok_db, DB = pcall(dofile, "plugins/vocabbuilder.koplugin/db.lua")
    if not ok_db or type(DB) ~= "table" or not DB.onSync then
        return false, "could not load vocabbuilder db.lua"
    end
    if type(DB.walCheckpoint) == "function" then
        DB.walCheckpoint()
    end
    local db_path = DB.path or DB_PATH

    -- 2. KOReader 2026.04+: Cloud storage plugin.
    if self.ui.cloudstorage and type(self.ui.cloudstorage.sync) == "function" then
        self.ui.cloudstorage:sync(server, db_path, DB.onSync, not interactive)
        return true
    end

    -- 3. KOReader <= 2026.03: legacy frontend/apps/cloudstorage/syncservice.
    local ok_sync, SyncService = pcall(require, "frontend/apps/cloudstorage/syncservice")
    if ok_sync and type(SyncService) == "table" and type(SyncService.sync) == "function" then
        SyncService.sync(server, db_path, DB.onSync, not interactive)
        return true
    end

    return false, "no cloud sync backend found"
end

function VocabAutoSync:_performSync(interactive)
    if (not self.enabled and not interactive) or self.syncing then
        return
    end
    local server = getVocabBuilderServer()
    if not server then
        self.last_note = _("cloud sync not configured")
        if interactive or not G_reader_settings:isTrue("vocabautosync_warned_unconfigured") then
            G_reader_settings:saveSetting("vocabautosync_warned_unconfigured", true)
            UIManager:show(InfoMessage:new{
                text = _("Vocabulary autosync: configure Vocabulary Builder → Cloud sync first."),
            })
        end
        return
    end
    if not NetworkMgr:isOnline() then
        self.last_note = _("waiting for Wi-Fi")
        logger.dbg("VocabAutoSync: offline before sync ran; will retry on reconnect")
        if interactive then
            UIManager:show(InfoMessage:new{
                text = _("Vocabulary autosync: Wi-Fi is off. Changes are queued and will sync when Wi-Fi connects."),
            })
        end
        return
    end

    self.syncing = true
    logger.info("VocabAutoSync: triggering Vocabulary Builder cloud sync")
    local ok, ran, reason = pcall(function()
        return self:_runCloudSync(server, interactive)
    end)
    self.syncing = false

    if ok and ran then
        self:_updateFingerprint()
        self:_setDirty(false)
        self.last_sync = os.time()
        self.last_note = nil
        G_reader_settings:saveSetting("vocabautosync_last_sync", self.last_sync)
        logger.info("VocabAutoSync: sync completed")
    else
        local err_msg = not ok and tostring(ran) or tostring(reason or "unknown error")
        self.last_note = err_msg
        logger.warn("VocabAutoSync: sync failed, keeping dirty flag:", err_msg)
        if interactive then
            UIManager:show(InfoMessage:new{
                text = T(_("Vocabulary autosync failed: %1"), err_msg),
            })
        end
    end
end

function VocabAutoSync:_schedulePeriodicCheck()
    if self.periodic_task then
        UIManager:unschedule(self.periodic_task)
    end
    self.periodic_task = function()
        self:_checkForChanges(5)
        self:_schedulePeriodicCheck()
    end
    UIManager:scheduleIn(PERIODIC_CHECK_SECONDS, self.periodic_task)
end

-- Event hooks -----------------------------------------------------------------

function VocabAutoSync:onWordLookedUp()
    if not self.enabled then
        return
    end
    -- Give Vocabulary Builder time to finish its SQLite insert (or user dialog).
    UIManager:scheduleIn(2, function()
        self:_checkForChanges(self.debounce_seconds)
    end)
end

function VocabAutoSync:onCloseWidget()
    -- Catches word removals made inside Vocabulary Builder or dictionary popup.
    self:_checkForChanges(self.debounce_seconds)
end

function VocabAutoSync:onNetworkConnected()
    if not self.enabled then
        return
    end
    -- Flush promptly before auto-disable Wi-Fi turns the radio back off.
    self:_checkForChanges(1)
    if self.dirty then
        self:_scheduleSync(1)
    end
end

function VocabAutoSync:onResume()
    self:_checkForChanges(3)
end

function VocabAutoSync:onSuspend()
    -- Snapshot dirty state before sleep so pending changes flush on next connect.
    if self.enabled and computeFingerprint() ~= self.last_fp then
        self:_setDirty(true)
    end
end

-- Menu ------------------------------------------------------------------------

function VocabAutoSync:addToMainMenu(menu_items)
    menu_items.vocabautosync = {
        text = _("Vocabulary autosync"),
        sorting_hint = "tools",
        sub_item_table = {
            {
                text = _("Enable autosync"),
                checked_func = function() return self.enabled end,
                callback = function()
                    self.enabled = not self.enabled
                    G_reader_settings:saveSetting("vocabautosync_enabled", self.enabled)
                    if self.enabled then
                        self:_checkForChanges(3)
                    else
                        self:_cancelScheduledSync()
                    end
                end,
            },
            {
                text_func = function()
                    return T(_("Debounce delay: %1 s"), self.debounce_seconds)
                end,
                callback = function()
                    local spin = SpinWidget:new{
                        value = self.debounce_seconds,
                        value_min = 5,
                        value_max = 300,
                        value_step = 5,
                        title_text = _("Autosync debounce (seconds)"),
                        callback = function(s)
                            self.debounce_seconds = s.value
                            G_reader_settings:saveSetting("vocabautosync_debounce", self.debounce_seconds)
                        end,
                    }
                    UIManager:show(spin)
                end,
            },
            {
                text = _("Sync now"),
                callback = function()
                    self:_setDirty(true)
                    self:_performSync(true)
                end,
            },
            {
                text_func = function()
                    local status = self.dirty and _("pending changes") or _("up to date")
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

return VocabAutoSync
