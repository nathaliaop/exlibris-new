-- KOReader user patch: 2-nook-highlight-menu.lua
-- Place in: koreader/patches/2-nook-highlight-menu.lua
--
-- Trims the text-selection popup to a clean 5-button rectangle:
--   Nook (underscore) | Quote (lighten)
--   Note              | Translate
--           Rabbit Hole (invert)

local DictQuickLookup = require("ui/widget/dictquicklookup")
local ReaderHighlight = require("apps/reader/modules/readerhighlight")
local UIManager = require("ui/uimanager")
local _ = require("gettext")

local orig_onShowHighlightMenu = ReaderHighlight.onShowHighlightMenu

local function saveWithDrawer(this, drawer, extend_to_sentence)
    if this.highlight_dialog then
        UIManager:close(this.highlight_dialog)
        this.highlight_dialog = nil
    end
    if this.hold_pos and not this.selected_text then
        this:highlightFromHoldPos()
    end
    if not (this.selected_text and this.selected_text.pos0 and this.selected_text.pos1) then
        return
    end
    this.selected_text.drawer = drawer
    this:saveHighlight(extend_to_sentence)
    this:clear()
end

function ReaderHighlight:onShowHighlightMenu(index)
    self._highlight_buttons = {
        ["01_nook"] = function(this)
            return {
                text = "Nook",
                enabled = this.hold_pos ~= nil,
                callback = function()
                    saveWithDrawer(this, "underscore", false)
                end,
            }
        end,
        ["02_quote"] = function(this)
            return {
                text = _("Quote"),
                enabled = this.hold_pos ~= nil,
                callback = function()
                    saveWithDrawer(this, "lighten", true)
                end,
            }
        end,
        ["03_note"] = function(this)
            return {
                text = _("Note"),
                enabled = this.hold_pos ~= nil,
                callback = function()
                    this:addNote()
                end,
            }
        end,
        ["04_translate"] = function(this, idx)
            return {
                text = _("Translate"),
                callback = function()
                    this:translate(idx)
                end,
            }
        end,
        ["05_rabbit_hole"] = function(this)
            return {
                text = "Rabbit Hole",
                enabled = this.hold_pos ~= nil,
                callback = function()
                    saveWithDrawer(this, "invert", false)
                end,
            }
        end,
    }

    return orig_onShowHighlightMenu(self, index)
end

-- Dictionary quick-lookup popup (single-word long press):
-- Relabel "Highlight" -> "Nook" and save as `underscore` (Nook) instead of `lighten`.
local orig_dict_init = DictQuickLookup.init
function DictQuickLookup:init()
    orig_dict_init(self)
    local btn = self.button_table and self.button_table:getButtonById("highlight")
    if btn then
        btn:setText("Nook", btn.width)
        btn.callback = function()
            self.save_highlight = not self.save_highlight
            local this = self.button_table:getButtonById("highlight")
            if this then
                this:setText(self.save_highlight and "Nook ✓" or "Nook", this.width)
                this:refresh()
            end
        end
    end
end

local orig_dict_onClose = DictQuickLookup.onClose
function DictQuickLookup:onClose(no_clear)
    if self.save_highlight and self.highlight then
        if self.highlight.hold_pos and not self.highlight.selected_text then
            self.highlight:highlightFromHoldPos()
        end
        if self.highlight.selected_text then
            self.highlight.selected_text.drawer = "underscore"
        end
    end
    return orig_dict_onClose(self, no_clear)
end
