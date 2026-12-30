local _ = require("gettext")
return {
    name = "highlightsautosync",
    fullname = _("Highlights autosync"),
    description = _([[Automatically uploads book highlights and notes as JSON to your Exlibris WebDAV server, queuing changes while offline until Wi-Fi reconnects.]]),
}
