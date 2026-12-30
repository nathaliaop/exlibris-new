local _ = require("gettext")
return {
    name = "vocabautosync",
    fullname = _("Vocabulary autosync"),
    description = _([[Automatically runs Vocabulary Builder cloud sync when words are added or removed, queuing changes while offline until Wi-Fi reconnects.]]),
}
