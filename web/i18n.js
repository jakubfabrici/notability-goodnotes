// gnnote web UI - translation table.
//
// Convention: any element with a `data-i18n="key"` attribute gets its text
// content replaced by STRINGS[lang][key]; `data-i18n-title`, `data-i18n-aria`
// and `data-i18n-placeholder` do the same for the title, aria-label and
// placeholder attributes.  Strings used from JavaScript go through t(key, vars);
// `{name}` placeholders are substituted from `vars`.

export const DEFAULT_LANG = "sk";
export const LANGS = ["sk", "en", "uk"];
// Each language is offered under its own name.
export const LANG_NAMES = { sk: "Slovenčina", en: "English", uk: "Українська" };

export const STRINGS = {
  sk: {
    "app.title": "gnnote – prevod poznámok medzi aplikáciami",
    "app.heading": "gnnote",
    "app.tagline": "Prevod poznámok medzi aplikáciami na ručné písanie. Rukopis zostáva upraviteľný. Súbor neopúšťa vaše zariadenie, pokiaľ nie je zapnutý serverový režim.",
    "app.supported": "Podporované formáty: {list}",
    "lang.label": "Jazyk",

    "drop.label": "Vyberte alebo sem pretiahnite poznámky",
    "drop.hint": "Jeden súbor, viac súborov naraz, priečinok alebo ZIP s poznámkami v priečinkoch",
    "drop.choose": "Vybrať súbory",
    "file.selected": "{name} ({size})",
    "file.badext": "Tento typ súboru nepoznám. Podporované sú súbory {list}.",
    "file.direction": "{from} → {to}",

    "options.heading": "Možnosti",
    "options.target": "Previesť do",
    "options.paper.legend": "Papier pri prevode do Notability",
    "options.paper.plain": "Obyčajný",
    "options.paper.plain.help": "Vstavané papiere GoodNotes sa nahradia papierom Notability; strany sa prispôsobia šírke. Odporúčané, overené na iPade.",
    "options.paper.pdf": "PDF",
    "options.paper.pdf.help": "Každá strana sa vloží ako PDF pozadie s pôvodným papierom GoodNotes (zachová linky a mriežky; menej overené).",
    "options.pressure": "Zachovať tlak pera (premenlivá hrúbka)",
    "options.pressure.help": "Vypnuté: každý ťah má konštantnú hrúbku.",
    "options.simplify": "Zjednodušenie ťahov (pt)",
    "options.simplify.help": "0 = vypnuté. Väčšie hodnoty odstránia drobné body a zmenšia súbor.",
    "options.pdfink.legend": "Rukopis v PDF",
    "options.pdfink.flatten": "Vkresliť do strany",
    "options.pdfink.flatten.help": "Vyzerá všade rovnako, ale ťahy sa už nedajú upravovať jednotlivo.",
    "options.pdfink.annotations": "Ako upraviteľné anotácie",
    "options.pdfink.annotations.help": "Každý ťah zostane samostatnou anotáciou: v PDF editoroch (napr. Acrobat, Náhľad) sa dá presunúť alebo zmazať a gnnote ho pri prevode späť načíta ako upraviteľný rukopis.",
    "options.none": "Pre tento formát nie sú ďalšie možnosti.",

    "convert": "Previesť",
    "convert.again": "Previesť znova",
    "reset": "Iný súbor",

    "progress.engine.loading": "Načítavam Python do prehliadača (prvýkrát ~13 MB)…",
    "progress.engine.bytes": "Stiahnuté {loaded} z {total}",
    "progress.engine.bytes.unknown": "Stiahnuté {loaded}",
    "progress.engine.package": "Inštalujem prevodník…",
    "progress.reading": "Čítam súbor…",
    "progress.converting": "Prevádzam {name}…",
    "progress.uploading": "Odosielam na server…",

    "result.heading": "Hotovo",
    "result.file": "Výstupný súbor",
    "result.stats": "Štatistika",
    "result.warnings": "Upozornenia",
    "result.warnings.none": "Žiadne upozornenia.",
    "result.download": "Stiahnuť",
    "result.share": "Zdieľať / Uložiť do Súborov",
    "result.share.failed": "Zdieľanie sa nepodarilo: {error}",
    "result.share.fallback": "Prehliadač tu zdieľanie nepovolil, súbor sa preto stiahol. Na iPade ho nájdete v aplikácii Súbory v priečinku Stiahnuté, odkiaľ ho otvoríte v aplikácii alebo presuniete.",
    "result.open.hint": "Na iPade otvorte stiahnutý súbor v aplikácii Súbory a zdieľajte ho do cieľovej aplikácie.",
    "result.warnings.lang": "Upozornenia prevodníka sú v angličtine.",
    "result.hosted.hint": "Táto stránka beží v chránenom prostredí, preto sa súbor uloží ako {saved}. V aplikácii Súbory ho premenujte na {name} a otvorte ho v cieľovej aplikácii (GoodNotes otvorí aj súbor .goodnotes.zip priamo).",
    "result.hosted.failed": "Uloženie sa nepodarilo: {error}",

    "stats.pages": "Strany",
    "stats.strokes": "Ťahy",
    "stats.images": "Obrázky",
    "stats.texts": "Textové polia",
    "stats.pdfs": "PDF dokumenty",
    "stats.size": "Veľkosť",

    "error.heading": "Prevod zlyhal",
    "error.traceback": "Technické podrobnosti",
    "error.engine": "Prevodník sa nepodarilo načítať: {error}",
    "error.engine.help": "Skontrolujte pripojenie na internet (Python sa sťahuje z CDN) alebo spustite lokálny server: python -m gnnote.server",
    "error.server": "Server odpovedal chybou {status}.",
    "error.toolarge": "Súbor ({size}) je väčší ako limit servera {limit}.",
    "error.noworker": "Tento prehliadač nepodporuje modulové Web Workery. Použite Safari 15+, Chrome alebo Firefox.",

    "engine.server": "Prevodník: server",
    "engine.browser": "Prevodník: v prehliadači (Pyodide)",
    "engine.unknown": "Prevodník: zisťujem…",
    "engine.failed": "Prevodník: nedostupný",

    "footer.privacy": "V režime prehliadača sa nič neodosiela na server.",
    "footer.source": "Zdrojový kód",
    "footer.version": "verzia {version}",

    "windows.heading": "Aplikácie pre Windows",
    "windows.intro": "Ako preniesť poznámky medzi iPadom a aplikáciami na písanie perom vo Windows. Zatiaľ neoverené na počítači s Windows.",
    "windows.goodnotes": "importujte súbor .goodnotes; späť: export do PDF s voľbou Editable (upraviteľné) a prevod tu.",
    "windows.noteastic": "PDF s voľbou „Ako upraviteľné anotácie“ (rukopis uvidíte, ale upravovať ho tam asi nepôjde); späť: Settings › Backup (.ntcbak, experimentálne, obsahuje celú knižnicu).",
    "windows.pdfapps": "PDF s voľbou „Ako upraviteľné anotácie“; späť: uložte PDF bez zlúčenia (flatten). Každý ťah má potom jednu hrúbku.",
    "windows.onenote": "File › Export: sekcia (.one) alebo celý zápisník (.onepkg); len smerom na iPad.",
    "windows.journal": "Export to OneNote, ďalej ako pri OneNote.",
    "windows.native": "ich vlastné súbory (.xopp, .sba, .excalidraw), oboma smermi; Rnote cez import a export .xopp (nie .rnote).",
    "windows.write": "súbory .svgz oboma smermi (vo Write zatiaľ neotvorené).",
    "windows.readonly": "Save as file › Samsung Notes file (.sdocx), resp. export .nebo; len smerom na iPad.",
    "windows.more": "Podrobnosti, cesty v menu a testovacia sada: docs/windows.md",

    // batches: a ZIP archive of notes, a folder, several files
    "drop.folder": "Vybrať priečinok",
    "drop.ipad": "Celý priečinok: v aplikácii Súbory podržte prst na priečinku › Komprimovať a potom tu vyberte vzniknutý súbor .zip.",
    "drop.empty": "V priečinku nie sú žiadne súbory.",
    "drop.truncated": "Priečinok má priveľa súborov, berie sa len prvých {n}.",
    "drop.failed": "Niektoré súbory sa nepodarilo otvoriť ({n}), napríklad {name}.",
    "convert.batch": "Previesť všetky",
    "batch.checking": "Kontrolujem obsah ZIP-u…",
    "batch.scanning": "Hľadám poznámky…",
    "batch.selection": "Vybrané súbory",
    "batch.files": "{name} – súbory: {count}, spolu {size}",
    "batch.files.unnamed": "Vybrané súbory: {count}, spolu {size}",
    "batch.found.one": "Našla sa {n} poznámka",
    "batch.found.few": "Našli sa {n} poznámky",
    "batch.found.many": "Našlo sa {n} poznámky",
    "batch.found.other": "Našlo sa {n} poznámok",
    "batch.infolders.one": "v {n} priečinku",
    "batch.infolders.few": "v {n} priečinkoch",
    "batch.infolders.many": "v {n} priečinka",
    "batch.infolders.other": "v {n} priečinkoch",
    "batch.none": "Nenašla sa žiadna poznámka, ktorú by sa dalo previesť.",
    "batch.copy": "Už sú vo formáte {format} a skopírujú sa bez zmeny: {n}",
    "batch.pdf": "Previesť aj PDF súbory ({n})",
    "batch.pdf.any": "Previesť aj PDF súbory",
    "batch.pdf.help": "Priečinok s poznámkami často obsahuje aj PDF exporty tých istých zošitov, preto sa PDF predvolene preskakujú.",
    "batch.skipped": "Ostatné súbory sa preskočia: {n} ({list})",
    "batch.skipped.noext": "bez prípony",
    "batch.list": "Zoznam poznámok ({n})",
    "batch.list.more": "… a ďalšie ({n})",
    "batch.server.folders": "Priečinky: {folders}.",
    "batch.server": "Poznámky medzi nimi vyhľadá server počas prevodu.",
    "batch.server.zip": "Poznámky v ZIP-e vyhľadá server počas prevodu.",
    "batch.disk": "Ukladať ZIP počas prevodu rovno na disk",
    "batch.disk.help": "Odporúčané pri veľkých archívoch: prevedené poznámky nemusia byť naraz v pamäti prehliadača. Prehliadač sa najprv opýta, kam súbor uložiť.",
    "batch.large": "Poznámky majú spolu {size}. Prehliadač drží prevedený ZIP v pamäti, kým ho neuložíte, a v súkromnom okne, na iPade či v prehliadači bez ukladania na disk naň nemusí mať dosť miesta.",
    "batch.large.disk": "Zaškrtnite nižšie „Ukladať ZIP počas prevodu rovno na disk“.",
    "batch.large.nodisk": "Chrome alebo Edge na počítači ho vedia počas prevodu ukladať rovno na disk; na ľubovoľnom počítači ho bez tohto obmedzenia prevedie gnnote batch.",
    "batch.progress.converting": "Prevádzam {i} z {total}: {path}",
    "batch.progress.copying": "Kopírujem {i} z {total}: {path}",
    "batch.progress.finishing": "Dokončujem ZIP…",
    "batch.progress.uploading": "Odosielam na server: {loaded} z {total}",
    "batch.progress.server": "Server prevádza poznámky…",
    "batch.cancel": "Zrušiť",
    "batch.cancel.server": "Zastaviť (nič sa neuloží)",
    "batch.cancelling": "Ruším: prevod sa zastaví po aktuálnej poznámke.",
    "batch.stopnow": "Zastaviť hneď",
    "batch.stopped": "Prevod bol zastavený, nič sa neuložilo.",
    "batch.result.done": "Hotovo",
    "batch.result.cancelled": "Zrušené – ZIP obsahuje to, čo sa stihlo previesť",
    "batch.result.hint": "ZIP zachováva priečinky a súbor gnnote-report.txt v ňom opisuje každú poznámku. Na iPade ho v aplikácii Súbory rozbalíte ťuknutím.",
    "batch.result.failed": "Poznámky, ktoré sa nepodarilo previesť",
    "batch.result.all": "Všetky poznámky ({n})",
    "batch.result.more": "… a ďalšie ({n}); všetky sú v gnnote-report.txt v ZIP-e",
    "batch.saved": "Uložené na disk ako {name}.",
    "batch.count.converted": "Prevedené",
    "batch.count.copied": "Skopírované bez zmeny",
    "batch.count.failed": "Nepodarilo sa",
    "batch.count.notProcessed": "Nespracované (zrušené)",
    "batch.count.skippedFiles": "Preskočené súbory",
    "batch.status.converted": "prevedené",
    "batch.status.copied": "skopírované",
    "batch.status.failed": "chyba",
    "batch.status.skipped": "nespracované",
    "batch.warnings": "Upozornenia: {n}",
    "batch.code.too_large": "Je príliš veľká na prehliadač. Preveďte ju na počítači príkazom gnnote convert.",
    "batch.code.too_large.server": "Je príliš veľká na to, aby sa tu dala previesť. Preveďte ju na počítači príkazom gnnote convert.",
    "batch.code.unreadable": "Súbor sa nedal prečítať: je v OneDrive, Google Drive alebo iCloud a nie je stiahnutý do zariadenia, alebo sa po výbere zmenil či presunul.",
    "batch.code.unreadable.zip": "Nedá sa vybaliť z archívu: súbor je v ZIP-e poškodený alebo zašifrovaný, alebo sa ZIP po výbere zmenil.",
    "batch.code.invalid": "Nie je to podporovaná poznámka alebo je poškodená.",
    "batch.code.budget": "Preskočené ochranou pred ZIP bombami (podozrivo vysoká kompresia alebo priveľa dát).",
    "batch.code.error": "Neočakávaná chyba prevodníka.",
    "batch.code.cancelled": "Nespracované, prevod bol zrušený.",
    "error.unreadable": "Súbor {name} sa nedá prečítať.",
    "error.unreadable.help": "Ak ide o priečinok, použite „Vybrať priečinok“ alebo ho skomprimujte do ZIP. Ak je súbor v OneDrive, Google Drive alebo iCloud Drive, sprístupnite ho offline („Vždy ponechať v tomto zariadení“ alebo ho stiahnite) a vyberte ho znova. Ak sa po výbere zmenil alebo presunul, vyberte ho znova.",
    "error.folder": "{name} je priečinok, nie súbor.",
    "error.folder.help": "Použite tlačidlo „Vybrať priečinok“ alebo priečinok skomprimujte do ZIP a vyberte ten.",
    "error.toolarge.browser": "Súbor {name} má {size}, čo je viac, ako zvládne prehliadač ({limit}).",
    "error.toolarge.browser.help": "Preveďte ho na počítači príkazom gnnote convert (pozri README projektu), ten nemá obmedzenie veľkosti.",
    "error.batch": "Prevod viacerých poznámok zlyhal: {error}",
    "error.batch.invalid": "{name} nie je čitateľný ZIP archív.",
    "error.batch.budget": "{name} sa nedá bezpečne otvoriť: {error}",
    "error.batch.output": "ZIP sa nepodarilo zapísať: {error}",
    "error.batch.blob": "Prehliadač neudržal prevedený ZIP ({size}) v pamäti.",
    "error.batch.blob.help.disk": "Preveďte ho znova so zaškrtnutým „Ukladať ZIP počas prevodu rovno na disk“ alebo zatvorte ostatné karty; súkromné okno má menej miesta. Na počítači ho bez tohto obmedzenia prevedie gnnote batch.",
    "error.batch.blob.help": "Preveďte ho v Chrome alebo Edge na počítači s ukladaním rovno na disk, alebo príkazom gnnote batch. Súkromné okno má menej miesta; pomôže aj prevádzať priečinok po menších častiach.",
  },
  en: {
    "app.title": "gnnote – convert notes between apps",
    "app.heading": "gnnote",
    "app.tagline": "Convert notes between handwriting apps with the handwriting kept editable. Your file never leaves the device unless the server engine is enabled.",
    "app.supported": "Supported formats: {list}",
    "lang.label": "Language",

    "drop.label": "Choose or drop your notes here",
    "drop.hint": "One file, several files at once, a folder or a ZIP of notes in folders",
    "drop.choose": "Choose files",
    "file.selected": "{name} ({size})",
    "file.badext": "Unsupported file type. Supported files: {list}.",
    "file.direction": "{from} → {to}",

    "options.heading": "Options",
    "options.target": "Convert to",
    "options.paper.legend": "Paper when converting to Notability",
    "options.paper.plain": "Plain",
    "options.paper.plain.help": "Built-in GoodNotes papers become Notability paper; pages scale to fit. Recommended, proven on iPad.",
    "options.paper.pdf": "PDF",
    "options.paper.pdf.help": "Every page becomes a PDF-backed page using the original GoodNotes paper (keeps lines and grids; less tested).",
    "options.pressure": "Keep pen pressure (variable width)",
    "options.pressure.help": "Off: every stroke gets a constant width.",
    "options.simplify": "Stroke simplification (pt)",
    "options.simplify.help": "0 = off. Larger values drop tiny points and shrink the file.",
    "options.pdfink.legend": "Handwriting in the PDF",
    "options.pdfink.flatten": "Draw into the page",
    "options.pdfink.flatten.help": "Looks the same everywhere, but the strokes can no longer be edited one by one.",
    "options.pdfink.annotations": "As editable annotations",
    "options.pdfink.annotations.help": "Every stroke stays a separate annotation: PDF editors (such as Acrobat or Preview) can move or delete it, and gnnote reads it back as editable handwriting when converting the PDF again.",
    "options.none": "This format has no further options.",

    "convert": "Convert",
    "convert.again": "Convert again",
    "reset": "Another file",

    "progress.engine.loading": "Loading Python into the browser (first time ~13 MB)…",
    "progress.engine.bytes": "Downloaded {loaded} of {total}",
    "progress.engine.bytes.unknown": "Downloaded {loaded}",
    "progress.engine.package": "Installing the converter…",
    "progress.reading": "Reading the file…",
    "progress.converting": "Converting {name}…",
    "progress.uploading": "Uploading to the server…",

    "result.heading": "Done",
    "result.file": "Output file",
    "result.stats": "Statistics",
    "result.warnings": "Warnings",
    "result.warnings.none": "No warnings.",
    "result.download": "Download",
    "result.share": "Share / Save to Files",
    "result.share.failed": "Sharing failed: {error}",
    "result.share.fallback": "The browser did not allow sharing here, so the file was downloaded instead. On an iPad it is in the Files app, in the Downloads folder, where you can open it in an app or move it.",
    "result.open.hint": "On iPad, open the downloaded file in Files and share it to the target app.",
    "result.warnings.lang": "",
    "result.hosted.hint": "This page runs in a sandboxed host, so the file is saved as {saved}. Rename it to {name} in the Files app and open it in the target app (GoodNotes opens .goodnotes.zip directly).",
    "result.hosted.failed": "Saving failed: {error}",

    "stats.pages": "Pages",
    "stats.strokes": "Strokes",
    "stats.images": "Images",
    "stats.texts": "Text boxes",
    "stats.pdfs": "PDF documents",
    "stats.size": "Size",

    "error.heading": "Conversion failed",
    "error.traceback": "Technical details",
    "error.engine": "The engine could not be loaded: {error}",
    "error.engine.help": "Check your internet connection (Python is downloaded from a CDN) or run the local server: python -m gnnote.server",
    "error.server": "The server answered with error {status}.",
    "error.toolarge": "The file ({size}) is larger than the server limit of {limit}.",
    "error.noworker": "This browser does not support module Web Workers. Use Safari 15+, Chrome or Firefox.",

    "engine.server": "Engine: server",
    "engine.browser": "Engine: in-browser (Pyodide)",
    "engine.unknown": "Engine: detecting…",
    "engine.failed": "Engine: unavailable",

    "footer.privacy": "In browser mode nothing is sent to a server.",
    "footer.source": "Source code",
    "footer.version": "version {version}",

    "windows.heading": "Windows apps",
    "windows.intro": "How notes move between the iPad and Windows pen apps. Not yet checked on a Windows PC.",
    "windows.goodnotes": "import the .goodnotes file; back: export a PDF as Editable and convert it here.",
    "windows.noteastic": "PDF “As editable annotations” (the handwriting shows but is probably not editable there); back: Settings › Backup (.ntcbak, experimental, holds the whole library).",
    "windows.pdfapps": "PDF “As editable annotations”; back: save the PDF without flattening. Each stroke then has one width.",
    "windows.onenote": "File › Export: a section (.one) or the notebook (.onepkg); towards the iPad only.",
    "windows.journal": "Export to OneNote, then as for OneNote.",
    "windows.native": "their own files (.xopp, .sba, .excalidraw), both ways; Rnote through .xopp import and export (not .rnote).",
    "windows.write": ".svgz files both ways (not yet opened in Write).",
    "windows.readonly": "Save as file › Samsung Notes file (.sdocx), or export .nebo; towards the iPad only.",
    "windows.more": "Details, menu paths and a test kit: docs/windows.md",

    // batches: a ZIP archive of notes, a folder, several files
    "drop.folder": "Choose folder",
    "drop.ipad": "A whole folder: in the Files app, touch and hold the folder › Compress, then choose the .zip it makes here.",
    "drop.empty": "The folder has no files.",
    "drop.truncated": "The folder has too many files; only the first {n} are taken.",
    "drop.failed": "Some files could not be opened ({n}), for example {name}.",
    "convert.batch": "Convert all",
    "batch.checking": "Checking what the ZIP holds…",
    "batch.scanning": "Looking for notes…",
    "batch.selection": "Selected files",
    "batch.files": "{name} – files: {count}, {size} in all",
    "batch.files.unnamed": "Selected files: {count}, {size} in all",
    "batch.found.one": "Found {n} note",
    "batch.found.few": "Found {n} notes",
    "batch.found.many": "Found {n} notes",
    "batch.found.other": "Found {n} notes",
    "batch.infolders.one": "in {n} folder",
    "batch.infolders.few": "in {n} folders",
    "batch.infolders.many": "in {n} folders",
    "batch.infolders.other": "in {n} folders",
    "batch.none": "No notes that can be converted were found.",
    "batch.copy": "Already in {format} format, copied unchanged: {n}",
    "batch.pdf": "Convert the PDF files too ({n})",
    "batch.pdf.any": "Convert the PDF files too",
    "batch.pdf.help": "A notes folder often holds PDF exports of the same notebooks as well, so PDFs are skipped by default.",
    "batch.skipped": "Other files are skipped: {n} ({list})",
    "batch.skipped.noext": "without an extension",
    "batch.list": "List of notes ({n})",
    "batch.list.more": "… and {n} more",
    "batch.server.folders": "Folders: {folders}.",
    "batch.server": "The server picks the notes out of them while converting.",
    "batch.server.zip": "The server picks the notes out of the ZIP while converting.",
    "batch.disk": "Save the ZIP straight to disk while converting",
    "batch.disk.help": "Recommended for large archives: the converted notes need not fit in the browser's memory at once. The browser first asks where to save the file.",
    "batch.large": "The notes add up to {size}. The browser keeps the converted ZIP in memory until you save it, and a private window, an iPad or a browser that cannot save straight to disk may not have room for that much.",
    "batch.large.disk": "Tick “Save the ZIP straight to disk while converting” below.",
    "batch.large.nodisk": "Desktop Chrome or Edge can save it straight to disk while converting; on any computer, gnnote batch converts it without this limit.",
    "batch.progress.converting": "Converting {i} of {total}: {path}",
    "batch.progress.copying": "Copying {i} of {total}: {path}",
    "batch.progress.finishing": "Finishing the ZIP…",
    "batch.progress.uploading": "Uploading to the server: {loaded} of {total}",
    "batch.progress.server": "The server is converting the notes…",
    "batch.cancel": "Cancel",
    "batch.cancel.server": "Stop (nothing is saved)",
    "batch.cancelling": "Cancelling: the conversion stops after the current note.",
    "batch.stopnow": "Stop now",
    "batch.stopped": "The conversion was stopped; nothing was saved.",
    "batch.result.done": "Done",
    "batch.result.cancelled": "Cancelled – the ZIP holds what was converted so far",
    "batch.result.hint": "The ZIP keeps the folders, and gnnote-report.txt inside it describes every note. On iPad, tap it in the Files app to unzip it.",
    "batch.result.failed": "Notes that could not be converted",
    "batch.result.all": "All notes ({n})",
    "batch.result.more": "… and {n} more; gnnote-report.txt in the ZIP lists them all",
    "batch.saved": "Saved to disk as {name}.",
    "batch.count.converted": "Converted",
    "batch.count.copied": "Copied unchanged",
    "batch.count.failed": "Failed",
    "batch.count.notProcessed": "Not processed (cancelled)",
    "batch.count.skippedFiles": "Files skipped",
    "batch.status.converted": "converted",
    "batch.status.copied": "copied",
    "batch.status.failed": "failed",
    "batch.status.skipped": "not processed",
    "batch.warnings": "Warnings: {n}",
    "batch.code.too_large": "Too large for the browser. Convert it on a computer with gnnote convert.",
    "batch.code.too_large.server": "Too large to convert here. Convert it on a computer with gnnote convert.",
    "batch.code.unreadable": "The file could not be read: it is in OneDrive, Google Drive or iCloud and not downloaded to this device, or it was changed or moved after it was chosen.",
    "batch.code.unreadable.zip": "It cannot be unpacked from the archive: the file is damaged or encrypted in the ZIP, or the ZIP changed after it was chosen.",
    "batch.code.invalid": "Not a supported note, or it is damaged.",
    "batch.code.budget": "Skipped by the ZIP-bomb guard (a suspicious compression ratio or too much data).",
    "batch.code.error": "Unexpected converter error.",
    "batch.code.cancelled": "Not processed: the conversion was cancelled.",
    "error.unreadable": "The file {name} could not be read.",
    "error.unreadable.help": "If it is a folder, use “Choose folder” or compress it to a ZIP. If the file lives in OneDrive, Google Drive or iCloud Drive, make it available offline (“Always keep on this device”, or download it) and choose it again. If it was changed or moved after you chose it, choose it again.",
    "error.folder": "{name} is a folder, not a file.",
    "error.folder.help": "Use “Choose folder”, or compress the folder to a ZIP and choose that.",
    "error.toolarge.browser": "The file {name} is {size}, more than the browser can handle ({limit}).",
    "error.toolarge.browser.help": "Convert it on a computer with gnnote convert (see the project's README), which has no size limit.",
    "error.batch": "The batch conversion failed: {error}",
    "error.batch.invalid": "{name} is not a readable ZIP archive.",
    "error.batch.budget": "{name} cannot be opened safely: {error}",
    "error.batch.output": "The ZIP could not be written: {error}",
    "error.batch.blob": "The browser could not keep the converted ZIP ({size}) in memory.",
    "error.batch.blob.help.disk": "Convert again with “Save the ZIP straight to disk while converting” ticked, or close other tabs; a private window has less room. On a computer, gnnote batch converts it without this limit.",
    "error.batch.blob.help": "Convert it in desktop Chrome or Edge, saving straight to disk, or with gnnote batch on a computer. A private window has less room; converting the folder in smaller parts also helps.",
  },
  uk: {
    "app.title": "gnnote – перенесення нотаток між застосунками",
    "app.heading": "gnnote",
    "app.tagline": "Конвертування нотаток між застосунками для рукописних записів. Рукописний текст залишається редагованим. Файл не залишає ваш пристрій, якщо не ввімкнено серверний режим.",
    "app.supported": "Підтримувані формати: {list}",
    "lang.label": "Мова",

    "drop.label": "Виберіть або перетягніть сюди нотатки",
    "drop.hint": "Один файл, кілька файлів одразу, папка або ZIP-архів із нотатками в папках",
    "drop.choose": "Вибрати файли",
    "file.selected": "{name} ({size})",
    "file.badext": "Цей тип файлу не підтримується. Підтримувані файли: {list}.",
    "file.direction": "{from} → {to}",

    "options.heading": "Параметри",
    "options.target": "Конвертувати в",
    "options.paper.legend": "Папір під час конвертування в Notability",
    "options.paper.plain": "Звичайний",
    "options.paper.plain.help": "Вбудований папір GoodNotes замінюється папером Notability; сторінки масштабуються за шириною. Рекомендовано, перевірено на iPad.",
    "options.paper.pdf": "PDF",
    "options.paper.pdf.help": "Кожна сторінка вставляється як PDF-фон з оригінальним папером GoodNotes (зберігає лінії та сітку; менш перевірено).",
    "options.pressure": "Зберегти натиск пера (змінна товщина)",
    "options.pressure.help": "Вимкнено: кожен штрих має сталу товщину.",
    "options.simplify": "Спрощення штрихів (pt)",
    "options.simplify.help": "0 = вимкнено. Більші значення прибирають дрібні точки та зменшують файл.",
    "options.pdfink.legend": "Рукопис у PDF",
    "options.pdfink.flatten": "Намалювати на сторінці",
    "options.pdfink.flatten.help": "Виглядає однаково всюди, але штрихи більше не можна редагувати окремо.",
    "options.pdfink.annotations": "Як редаговані анотації",
    "options.pdfink.annotations.help": "Кожен штрих залишається окремою анотацією: у PDF-редакторах (наприклад, Acrobat чи «Перегляд») його можна перемістити або видалити, а gnnote під час зворотного конвертування знову прочитає його як редагований рукопис.",
    "options.none": "Для цього формату немає додаткових параметрів.",

    "convert": "Конвертувати",
    "convert.again": "Конвертувати ще раз",
    "reset": "Інший файл",

    "progress.engine.loading": "Завантажую Python у браузер (уперше ~13 МБ)…",
    "progress.engine.bytes": "Завантажено {loaded} з {total}",
    "progress.engine.bytes.unknown": "Завантажено {loaded}",
    "progress.engine.package": "Встановлюю конвертер…",
    "progress.reading": "Читаю файл…",
    "progress.converting": "Конвертую {name}…",
    "progress.uploading": "Надсилаю на сервер…",

    "result.heading": "Готово",
    "result.file": "Вихідний файл",
    "result.stats": "Статистика",
    "result.warnings": "Попередження",
    "result.warnings.none": "Попереджень немає.",
    "result.download": "Завантажити",
    "result.share": "Поділитися / Зберегти у Файли",
    "result.share.failed": "Не вдалося поділитися: {error}",
    "result.share.fallback": "Браузер тут не дозволив поділитися, тому файл завантажено. На iPad він у застосунку «Файли», у теці «Завантаження», звідки його можна відкрити в застосунку або перемістити.",
    "result.open.hint": "На iPad відкрийте завантажений файл у застосунку «Файли» й поділіться ним у потрібний застосунок.",
    "result.warnings.lang": "Попередження конвертера показано англійською мовою.",
    "result.hosted.hint": "Ця сторінка працює в ізольованому середовищі, тому файл буде збережено як {saved}. Перейменуйте його на {name} у застосунку «Файли» й відкрийте в потрібному застосунку (GoodNotes відкриває .goodnotes.zip напряму).",
    "result.hosted.failed": "Не вдалося зберегти: {error}",

    "stats.pages": "Сторінки",
    "stats.strokes": "Штрихи",
    "stats.images": "Зображення",
    "stats.texts": "Текстові поля",
    "stats.pdfs": "PDF-документи",
    "stats.size": "Розмір",

    "error.heading": "Не вдалося конвертувати",
    "error.traceback": "Технічні подробиці",
    "error.engine": "Не вдалося завантажити конвертер: {error}",
    "error.engine.help": "Перевірте підключення до інтернету (Python завантажується з CDN) або запустіть локальний сервер: python -m gnnote.server",
    "error.server": "Сервер відповів помилкою {status}.",
    "error.toolarge": "Файл ({size}) більший за ліміт сервера {limit}.",
    "error.noworker": "Цей браузер не підтримує модульні Web Workers. Використайте Safari 15+, Chrome або Firefox.",

    "engine.server": "Конвертер: сервер",
    "engine.browser": "Конвертер: у браузері (Pyodide)",
    "engine.unknown": "Конвертер: визначаю…",
    "engine.failed": "Конвертер: недоступний",

    "footer.privacy": "У режимі браузера нічого не надсилається на сервер.",
    "footer.source": "Вихідний код",
    "footer.version": "версія {version}",

    "windows.heading": "Застосунки для Windows",
    "windows.intro": "Як переносити нотатки між iPad і застосунками для письма пером у Windows. Ще не перевірено на комп’ютері з Windows.",
    "windows.goodnotes": "імпортуйте файл .goodnotes; назад: експорт у PDF як Editable (редагований) і конвертація тут.",
    "windows.noteastic": "PDF з опцією «Як редаговані анотації» (рукопис буде видно, але редагувати його там, імовірно, не вийде); назад: Settings › Backup (.ntcbak, експериментально, містить усю бібліотеку).",
    "windows.pdfapps": "PDF з опцією «Як редаговані анотації»; назад: збережіть PDF без зведення (flatten). Кожен штрих тоді матиме одну товщину.",
    "windows.onenote": "File › Export: розділ (.one) або весь блокнот (.onepkg); лише в бік iPad.",
    "windows.journal": "Export to OneNote, далі як для OneNote.",
    "windows.native": "їхні власні файли (.xopp, .sba, .excalidraw), в обидва боки; Rnote — через імпорт і експорт .xopp (не .rnote).",
    "windows.write": "файли .svgz в обидва боки (у Write ще не відкривалися).",
    "windows.readonly": "Save as file › Samsung Notes file (.sdocx) або експорт .nebo; лише в бік iPad.",
    "windows.more": "Подробиці, шляхи в меню й тестовий набір: docs/windows.md",

    // batches: a ZIP archive of notes, a folder, several files
    "drop.folder": "Вибрати папку",
    "drop.ipad": "Ціла папка: у застосунку «Файли» торкніться й утримуйте папку › «Стиснути», а потім виберіть тут отриманий файл .zip.",
    "drop.empty": "У папці немає файлів.",
    "drop.truncated": "У папці забагато файлів, береться лише перших {n}.",
    "drop.failed": "Деякі файли не вдалося відкрити ({n}), наприклад {name}.",
    "convert.batch": "Конвертувати всі",
    "batch.checking": "Перевіряю вміст ZIP-архіву…",
    "batch.scanning": "Шукаю нотатки…",
    "batch.selection": "Вибрані файли",
    "batch.files": "{name} – файлів: {count}, загалом {size}",
    "batch.files.unnamed": "Вибрані файли: {count}, загалом {size}",
    "batch.found.one": "Знайдено {n} нотатку",
    "batch.found.few": "Знайдено {n} нотатки",
    "batch.found.many": "Знайдено {n} нотаток",
    "batch.found.other": "Знайдено {n} нотатки",
    "batch.infolders.one": "у {n} папці",
    "batch.infolders.few": "у {n} папках",
    "batch.infolders.many": "у {n} папках",
    "batch.infolders.other": "у {n} папки",
    "batch.none": "Не знайдено жодної нотатки, яку можна конвертувати.",
    "batch.copy": "Уже у форматі {format}, буде скопійовано без змін: {n}",
    "batch.pdf": "Конвертувати також PDF-файли ({n})",
    "batch.pdf.any": "Конвертувати також PDF-файли",
    "batch.pdf.help": "Папка з нотатками часто містить і PDF-експорти тих самих зошитів, тому PDF типово пропускаються.",
    "batch.skipped": "Інші файли буде пропущено: {n} ({list})",
    "batch.skipped.noext": "без розширення",
    "batch.list": "Список нотаток ({n})",
    "batch.list.more": "… і ще {n}",
    "batch.server.folders": "Папок: {folders}.",
    "batch.server": "Сервер вибере з них нотатки під час конвертування.",
    "batch.server.zip": "Сервер знайде нотатки в ZIP-архіві під час конвертування.",
    "batch.disk": "Зберігати ZIP одразу на диск під час конвертування",
    "batch.disk.help": "Рекомендовано для великих архівів: конвертовані нотатки не мусять одночасно вміщатися в пам’ять браузера. Спершу браузер запитає, куди зберегти файл.",
    "batch.large": "Нотатки разом мають розмір {size}. Браузер тримає конвертований ZIP у пам’яті, доки ви його не збережете, і в приватному вікні, на iPad чи в браузері без збереження на диск для нього може забракнути місця.",
    "batch.large.disk": "Позначте нижче «Зберігати ZIP одразу на диск під час конвертування».",
    "batch.large.nodisk": "Chrome або Edge на комп’ютері можуть під час конвертування зберігати його одразу на диск; на будь-якому комп’ютері його без цього обмеження конвертує gnnote batch.",
    "batch.progress.converting": "Конвертую {i} з {total}: {path}",
    "batch.progress.copying": "Копіюю {i} з {total}: {path}",
    "batch.progress.finishing": "Завершую ZIP…",
    "batch.progress.uploading": "Надсилаю на сервер: {loaded} з {total}",
    "batch.progress.server": "Сервер конвертує нотатки…",
    "batch.cancel": "Скасувати",
    "batch.cancel.server": "Зупинити (нічого не збережеться)",
    "batch.cancelling": "Скасовую: конвертування зупиниться після поточної нотатки.",
    "batch.stopnow": "Зупинити негайно",
    "batch.stopped": "Конвертування зупинено, нічого не збережено.",
    "batch.result.done": "Готово",
    "batch.result.cancelled": "Скасовано – ZIP містить те, що встигло сконвертуватися",
    "batch.result.hint": "ZIP зберігає структуру папок, а файл gnnote-report.txt у ньому описує кожну нотатку. На iPad торкніться архіву в застосунку «Файли», щоб розпакувати його.",
    "batch.result.failed": "Нотатки, які не вдалося конвертувати",
    "batch.result.all": "Усі нотатки ({n})",
    "batch.result.more": "… і ще {n}; усі вони є у gnnote-report.txt в ZIP-архіві",
    "batch.saved": "Збережено на диск як {name}.",
    "batch.count.converted": "Конвертовано",
    "batch.count.copied": "Скопійовано без змін",
    "batch.count.failed": "Не вдалося",
    "batch.count.notProcessed": "Не оброблено (скасовано)",
    "batch.count.skippedFiles": "Пропущені файли",
    "batch.status.converted": "конвертовано",
    "batch.status.copied": "скопійовано",
    "batch.status.failed": "помилка",
    "batch.status.skipped": "не оброблено",
    "batch.warnings": "Попереджень: {n}",
    "batch.code.too_large": "Завелика для браузера. Конвертуйте її на комп’ютері командою gnnote convert.",
    "batch.code.too_large.server": "Завелика, щоб конвертувати її тут. Конвертуйте її на комп’ютері командою gnnote convert.",
    "batch.code.unreadable": "Файл не вдалося прочитати: він в OneDrive, Google Drive або iCloud і не завантажений на пристрій, або його змінили чи перемістили після вибору.",
    "batch.code.unreadable.zip": "Не вдається розпакувати з архіву: файл у ZIP пошкоджений або зашифрований, або ZIP змінився після вибору.",
    "batch.code.invalid": "Це не підтримувана нотатка, або її пошкоджено.",
    "batch.code.budget": "Пропущено захистом від ZIP-бомб (підозріло високе стиснення або забагато даних).",
    "batch.code.error": "Неочікувана помилка конвертера.",
    "batch.code.cancelled": "Не оброблено: конвертування скасовано.",
    "error.unreadable": "Файл {name} не вдалося прочитати.",
    "error.unreadable.help": "Якщо це папка, скористайтеся кнопкою «Вибрати папку» або стисніть її в ZIP. Якщо файл зберігається в OneDrive, Google Drive чи iCloud Drive, зробіть його доступним офлайн («Завжди зберігати на цьому пристрої» або завантажте його) і виберіть знову. Якщо після вибору файл змінили або перемістили, виберіть його знову.",
    "error.folder": "{name} — це папка, а не файл.",
    "error.folder.help": "Скористайтеся кнопкою «Вибрати папку» або стисніть папку в ZIP і виберіть його.",
    "error.toolarge.browser": "Файл {name} має розмір {size}, це більше, ніж може обробити браузер ({limit}).",
    "error.toolarge.browser.help": "Конвертуйте його на комп’ютері командою gnnote convert (див. README проєкту), вона не має обмеження розміру.",
    "error.batch": "Пакетне конвертування не вдалося: {error}",
    "error.batch.invalid": "{name} не є читабельним ZIP-архівом.",
    "error.batch.budget": "{name} не можна безпечно відкрити: {error}",
    "error.batch.output": "Не вдалося записати ZIP: {error}",
    "error.batch.blob": "Браузер не зміг утримати конвертований ZIP ({size}) у пам’яті.",
    "error.batch.blob.help.disk": "Конвертуйте ще раз, позначивши «Зберігати ZIP одразу на диск під час конвертування», або закрийте інші вкладки; у приватному вікні менше місця. На комп’ютері його без цього обмеження конвертує gnnote batch.",
    "error.batch.blob.help": "Конвертуйте його в Chrome або Edge на комп’ютері зі збереженням одразу на диск, або командою gnnote batch. У приватному вікні менше місця; допоможе й конвертування папки меншими частинами.",
  },
};

let current = DEFAULT_LANG;

export function currentLang() {
  return current;
}

/** Look up a string in the current language, falling back to English, then the key. */
export function t(key, vars) {
  const table = STRINGS[current] || STRINGS[DEFAULT_LANG];
  let s = table[key];
  if (s === undefined) s = STRINGS.en[key];
  if (s === undefined) s = key;
  if (vars) {
    for (const [k, v] of Object.entries(vars)) {
      s = s.split("{" + k + "}").join(String(v));
    }
  }
  return s;
}

/**
 * t() for a count: picks `key.one`, `key.few`, `key.many` or `key.other` by the current
 * language's plural rules (Intl.PluralRules: Slovak 2-4 "few", Ukrainian 5+ "many") and
 * substitutes {n} with the count.  Every language defines all four forms.
 */
export function tn(key, n, vars) {
  let form = "other";
  try {
    form = new Intl.PluralRules(current).select(n);
  } catch (e) {
    /* very old engine: "other" */
  }
  const table = STRINGS[current] || STRINGS[DEFAULT_LANG];
  const full = table[key + "." + form] !== undefined ? key + "." + form : key + ".other";
  return t(full, Object.assign({ n: n }, vars || {}));
}

/** Set the language and re-translate every data-i18n* element under root. */
export function applyLanguage(lang, root) {
  current = LANGS.includes(lang) ? lang : DEFAULT_LANG;
  const doc = root || document;
  doc.querySelectorAll("[data-i18n]").forEach((el) => {
    el.textContent = t(el.getAttribute("data-i18n"));
  });
  doc.querySelectorAll("[data-i18n-title]").forEach((el) => {
    el.setAttribute("title", t(el.getAttribute("data-i18n-title")));
  });
  doc.querySelectorAll("[data-i18n-aria]").forEach((el) => {
    el.setAttribute("aria-label", t(el.getAttribute("data-i18n-aria")));
  });
  doc.querySelectorAll("[data-i18n-placeholder]").forEach((el) => {
    el.setAttribute("placeholder", t(el.getAttribute("data-i18n-placeholder")));
  });
  if (typeof document !== "undefined") {
    document.documentElement.lang = current;
    document.title = t("app.title");
  }
  return current;
}

/** Initial language: stored preference, else the Slovak default. */
export function initialLang() {
  try {
    const stored = localStorage.getItem("gnnote.lang");
    if (stored && LANGS.includes(stored)) return stored;
  } catch (e) {
    /* storage may be unavailable (private mode) */
  }
  // No stored choice: follow the browser (Czech readers get Slovak); other languages get English.
  const wanted = (typeof navigator !== "undefined" && (navigator.languages || [navigator.language])) || [];
  for (const tag of wanted) {
    const base = String(tag || "").toLowerCase().split("-")[0];
    if (base === "cs") return "sk";
    if (LANGS.includes(base)) return base;
  }
  return wanted.length ? "en" : DEFAULT_LANG;
}

export function rememberLang(lang) {
  try {
    localStorage.setItem("gnnote.lang", lang);
  } catch (e) {
    /* ignore */
  }
}
