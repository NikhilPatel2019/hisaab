"""The built-in rules: well-known Indian merchants and narration patterns.

They sit below your own rules, so yours always win, and each can be switched off. The app
writes them into the rules table on start-up; a rule you switched off stays off across updates.
Change PACK_VERSION whenever this list changes.

Payee patterns are matched against the payee's letters only, lowercase ('Swiggy Ltd.' →
'swiggyltd'). Narration and remark patterns are case-insensitive regular expressions.
"""

from __future__ import annotations

from dataclasses import dataclass

PACK_VERSION = "2026-12-12.1"


@dataclass(frozen=True)
class Builtin:
    key: str
    category: str
    field: str
    op: str
    pattern: str
    payee: str | None = None
    direction: str | None = None


def _n(key: str, category: str, pattern: str, direction: str | None = None) -> Builtin:
    """A narration pattern."""
    return Builtin(key, category, "narration", "pattern", pattern, None, direction)


def _m(key: str, category: str, pattern: str, payee: str | None) -> Builtin:
    """A merchant, by the letters of its payee name ('^swiggy' matches 'Swiggy Limite')."""
    return Builtin(key, category, "payee", "pattern", pattern, payee)


PACK: list[Builtin] = [
    # --- money between your own accounts, and the bank's own entries -------------------------
    Builtin("own-name", "Own transfer", "payee", "own_name", "your own name"),
    _n(
        "refund",
        "Refunds & cashback",
        r"^rev-upi|\brev(ersal)?\b|refund|cashback|cash back|\bbhim\b.*\bcb\b|reward",
        "in",
    ),
    _n(
        "card-bill-cred",
        "Card bill payment",
        r"\bcred ?club\b|\bdreamplug\b|/cred/|\bcred\.club|^upi/cred\b",
        "out",
    ),
    _n(
        "card-bill-bank",
        "Card bill payment",
        r"(bbps|billdesk|bppy|bill ?pay).*(card|\bcc\b|credit)"
        r"|(card|\bcc\b|credit).*(bbps|billdesk|bppy)"
        r"|credit ?card (payment|bill|dues)|\bcc ?(bill|payment)\b|\bccpay",
        "out",
    ),
    _n(
        "card-bill-received",
        "Card bill payment",
        r"payment received|tele ?transfer credit|\bbppy\b|\bbbps\b|billdesk|\bcred\b"
        r"|thank you for (your )?payment|net ?banking (payment|transfer)",
        "in",
    ),
    _n("cash-atm", "Cash withdrawal", r"\batm\b|\batw\b|cash ?wdl|cash withdrawal|\bnwd\b|\beaw\b"),
    _n(
        "interest-paid",
        "Interest",
        r"int\.?\s*pd|interest (paid|credit|earned)|\bint\.?\s*cr\b|\bsb int|savings interest",
        "in",
    ),
    _n("salary", "Salary", r"\bsal(ary)?\b|\bbonus\b|payroll", "in"),
    _n("dividend", "Dividends", r"\bdiv(idend)?\b|ach c-|interim div|final div", "in"),
    _n(
        "bank-charges",
        "Fees & charges",
        r"\bchrg|\bcharges?\b|sms alert|annual fee|joining fee|late (payment )?fee|min(imum)? bal"
        r"|finance charge|interest charge|^[ics]?gst\b|fuel surcharge|\bamc\b|penal",
        "out",
    ),
    _n(
        "tax",
        "Taxes",
        r"income ?tax|\bcbdt\b|oltas|tin/nsdl|advance tax|self assessment|\bgst payment"
        r"|property ?tax|\bchallan\b",
        "out",
    ),
    _n(
        "mutual-funds",
        "SIP & mutual funds",
        r"bse ?star|\bmf\b|mutual ?fund|\bcams\b|\bkfin|karvy|\biccl\b|indian clearing"
        r"|\bsip\b|zerodha coin|kuvera|paytm money|ppfas|nippon india mf|mirae asset",
        "out",
    ),
    _n(
        "brokers",
        "Shares & broker",
        r"zerodha|upstox|rksv|angel ?(one|broking)|5paisa|icici ?sec|hdfc ?sec|kotak ?sec"
        r"|motilal|\bdhan\b|nextbillion|groww",
        "out",
    ),
    _n(
        "deposits",
        "Deposits (FD/RD)",
        r"\bfd\b|fixed deposit|\brd\b|recurring dep|\btd booked|sweep",
    ),
    _n(
        "retirement",
        "Retirement (EPF/PPF/NPS)",
        r"\bppf\b|\bnps\b|\bpran\b|nsdl e-?gov|protean|\bepf\b|epfo",
        "out",
    ),
    _n("loan-emi", "Loan EMI", r"\bemi\b|\bloan\b|bajaj ?fin", "out"),
    Builtin("rent-remark", "Rent", "remark", "pattern", r"^(house |flat |room )?rent\b"),
    # --- groceries and quick commerce ---------------------------------------------------------
    _m("instamart", "Groceries", r"^swiggyinstamart|^instamart", "Swiggy Instamart"),
    _m(
        "bigbasket",
        "Groceries",
        r"^bigbasket|^innovativeretail|^bbdaily|^supermarketgrocery",
        "BigBasket",
    ),
    _m("blinkit", "Groceries", r"^blinkit|^grofers|^blinkcommerce", "Blinkit"),
    _m("zepto", "Groceries", r"^zepto|^kiranakart|^geddit", "Zepto"),
    _m("dmart", "Groceries", r"^dmart|^avenuesupermarts|^avenueecommerce", "DMart"),
    _m(
        "jiomart",
        "Groceries",
        r"^jiomart|^reliancefresh|^reliancesmart|^relianceretail",
        "Reliance Retail",
    ),
    _m("naturesbasket", "Groceries", r"^naturesbasket", "Nature's Basket"),
    _m("moreretail", "Groceries", r"^moreretail|^moresupermarket|^moremegastore", "More"),
    _m("spencers", "Groceries", r"^spencers", "Spencer's"),
    _m("starbazaar", "Groceries", r"^starbazaar|^starmarket", "Star Bazaar"),
    _m("ratnadeep", "Groceries", r"^ratnadeep", "Ratnadeep"),
    _m("countrydelight", "Groceries", r"^countrydelight", "Country Delight"),
    _m("milkbasket", "Groceries", r"^milkbasket", "Milkbasket"),
    _m("licious", "Groceries", r"^licious|^delightfulgourmet", "Licious"),
    _m("freshtohome", "Groceries", r"^freshtohome", "FreshToHome"),
    _m("amazonfresh", "Groceries", r"^amazonfresh", "Amazon Fresh"),
    _m("flipkartminutes", "Groceries", r"^flipkartminutes|^flipkartgrocery", "Flipkart Minutes"),
    # --- food -----------------------------------------------------------------------------------
    _m("swiggy", "Food delivery", r"^swiggy|^bundltechnolog", "Swiggy"),
    _m("zomato", "Food delivery", r"^zomato|^eternal", "Zomato"),
    _m("eatsure", "Food delivery", r"^eatsure|^rebelfoods|^faasos|^behrouz|^ovenstory", "EatSure"),
    _m("eatclub", "Food delivery", r"^eatclub|^boxeight", "EatClub"),
    _m("dominos", "Dining out", r"^dominos|^jubilantfood", "Domino's"),
    _m("mcdonalds", "Dining out", r"^mcdonald|^hardcastle|^westlife|^connaughtplaza", "McDonald's"),
    _m("kfc", "Dining out", r"^kfc|^devyani", "KFC"),
    _m("pizzahut", "Dining out", r"^pizzahut|^sapphirefoods", "Pizza Hut"),
    _m("burgerking", "Dining out", r"^burgerking|^restaurantbrands", "Burger King"),
    _m("subway", "Dining out", r"^subway", "Subway"),
    _m("starbucks", "Dining out", r"^starbucks|^tatastarbucks", "Starbucks"),
    _m("haldirams", "Dining out", r"^haldiram", "Haldiram's"),
    _m("barbeque", "Dining out", r"^barbequenation|^barbeque", "Barbeque Nation"),
    _m("thirdwave", "Dining out", r"^thirdwave", "Third Wave Coffee"),
    _m("bluetokai", "Dining out", r"^bluetokai", "Blue Tokai"),
    _m("ccd", "Dining out", r"^cafecoffeeday|^coffeeday", "Cafe Coffee Day"),
    _m("wowmomo", "Dining out", r"^wowmomo", "Wow! Momo"),
    _m("dineout", "Dining out", r"^eazydiner|^dineout|^magicpin", "Dining offer app"),
    _m("theobroma", "Dining out", r"^theobroma", "Theobroma"),
    _m("chaayos", "Snacks & drinks", r"^chaayos|^sunshineteahouse", "Chaayos"),
    _m("chaipoint", "Snacks & drinks", r"^chaipoint|^mountainpeak", "Chai Point"),
    _m("baskinrobbins", "Snacks & drinks", r"^baskinrobbins|^gravissfoods", "Baskin Robbins"),
    _m("naturals", "Snacks & drinks", r"^naturalsicecream|^kamathsnaturals", "Natural's Ice Cream"),
    # --- shopping --------------------------------------------------------------------------------
    _m("amazon", "Shopping", r"^amazon(?!prime|fresh|web|aws)|^amzn|^clicktech", "Amazon"),
    _m("flipkart", "Shopping", r"^flipkart|^fkrt|^instakart", "Flipkart"),
    _m("meesho", "Shopping", r"^meesho|^fashnear", "Meesho"),
    _m("tatacliq", "Shopping", r"^tatacliq|^tataunistore", "Tata CLiQ"),
    _m("snapdeal", "Shopping", r"^snapdeal", "Snapdeal"),
    _m("firstcry", "Shopping", r"^firstcry|^brainbees", "FirstCry"),
    _m("decathlon", "Shopping", r"^decathlon", "Decathlon"),
    _m("lenskart", "Shopping", r"^lenskart", "Lenskart"),
    _m("shoppersstop", "Clothes", r"^shoppersstop", "Shoppers Stop"),
    _m("myntra", "Clothes", r"^myntra", "Myntra"),
    _m("ajio", "Clothes", r"^ajio", "AJIO"),
    _m("westside", "Clothes", r"^westside|^trentltd|^trentlimited|^zudio", "Westside / Zudio"),
    _m("zara", "Clothes", r"^zara|^inditex", "Zara"),
    _m("hm", "Clothes", r"^hennesmauritz|^handm", "H&M"),
    _m(
        "lifestyle",
        "Clothes",
        r"^lifestyleinternational|^lifestylestores|^maxfashion|^maxhypermarket",
        "Lifestyle / Max",
    ),
    _m("pantaloons", "Clothes", r"^pantaloons|^adityabirlafashion", "Pantaloons"),
    _m("uniqlo", "Clothes", r"^uniqlo", "Uniqlo"),
    _m("fabindia", "Clothes", r"^fabindia", "Fabindia"),
    _m("bewakoof", "Clothes", r"^bewakoof", "Bewakoof"),
    _m("souledstore", "Clothes", r"^souledstore|^thesouledstore", "The Souled Store"),
    _m("manyavar", "Clothes", r"^manyavar|^vedantfashions", "Manyavar"),
    _m("bata", "Clothes", r"^bataindia|^bata$", "Bata"),
    _m("sportswear", "Clothes", r"^puma|^nike|^adidas|^reebok|^skechers", "Sportswear"),
    _m("croma", "Gadgets & electronics", r"^croma|^infinitiretail", "Croma"),
    _m("reliancedigital", "Gadgets & electronics", r"^reliancedigital", "Reliance Digital"),
    _m("vijaysales", "Gadgets & electronics", r"^vijaysales", "Vijay Sales"),
    _m(
        "apple-store",
        "Gadgets & electronics",
        r"^appleindia|^applestore|^imaginestore|^unicornstore",
        "Apple",
    ),
    _m("samsung", "Gadgets & electronics", r"^samsung", "Samsung"),
    _m("oneplus", "Gadgets & electronics", r"^oneplus", "OnePlus"),
    _m("xiaomi", "Gadgets & electronics", r"^xiaomi|^mistore", "Xiaomi"),
    _m("boat", "Gadgets & electronics", r"^boatlifestyle|^imaginemarketing", "boAt"),
    _m("pcmakers", "Gadgets & electronics", r"^dellindia|^lenovo|^hpindia|^asus", "Computer maker"),
    _m("ikea", "Home & repairs", r"^ikea", "IKEA"),
    _m("pepperfry", "Home & repairs", r"^pepperfry", "Pepperfry"),
    _m("urbanladder", "Home & repairs", r"^urbanladder", "Urban Ladder"),
    _m("homecentre", "Home & repairs", r"^homecentre|^homestop", "Home Centre"),
    _m("wakefit", "Home & repairs", r"^wakefit", "Wakefit"),
    _m("asianpaints", "Home & repairs", r"^asianpaints", "Asian Paints"),
    _m("livspace", "Home & repairs", r"^livspace|^homelane", "Interiors"),
    # --- travel and getting around ---------------------------------------------------------------
    _m("irctc", "Travel", r"^irctc|^indianrailway", "IRCTC"),
    _m("makemytrip", "Travel", r"^makemytrip|^mmt", "MakeMyTrip"),
    _m("goibibo", "Travel", r"^goibibo|^ibibo", "Goibibo"),
    _m("cleartrip", "Travel", r"^cleartrip", "Cleartrip"),
    _m("yatra", "Travel", r"^yatra", "Yatra"),
    _m("ixigo", "Travel", r"^ixigo|^letravenues", "ixigo"),
    _m("easemytrip", "Travel", r"^easemytrip|^easytrip", "EaseMyTrip"),
    _m("indigo", "Travel", r"^indigo|^interglobe", "IndiGo"),
    _m("airindia", "Travel", r"^airindia|^vistara|^tatasia", "Air India"),
    _m("akasa", "Travel", r"^akasa|^snvaviation", "Akasa Air"),
    _m("spicejet", "Travel", r"^spicejet", "SpiceJet"),
    _m("redbus", "Travel", r"^redbus|^abhibus|^zingbus", "Bus tickets"),
    _m("oyo", "Travel", r"^oyo|^oravel", "OYO"),
    _m("airbnb", "Travel", r"^airbnb", "Airbnb"),
    _m("booking", "Travel", r"^bookingcom|^agoda", "Hotel booking"),
    _m("uber", "Local transport", r"^uber", "Uber"),
    _m("ola", "Local transport", r"^olacabs|^ola$|^anitechnolog|^olaelectric", "Ola"),
    _m("rapido", "Local transport", r"^rapido|^roppen", "Rapido"),
    _m("nammayatri", "Local transport", r"^nammayatri|^movingtech", "Namma Yatri"),
    _m("bluesmart", "Local transport", r"^bluesmart", "BluSmart"),
    _m(
        "metro",
        "Local transport",
        r"metrorail|^dmrc|^bmrcl|^mmrcl|^mumbaimetro|^chennaimetro|^hyderabadmetro",
        "Metro",
    ),
    _m("fastag", "Local transport", r"fastag|^ihmcl|^nhai|^netc", "FASTag"),
    _m("chalo", "Local transport", r"^chalo|^zophop", "Chalo"),
    _m("yulu", "Local transport", r"^yulu|^bounce", "Bike rental"),
    _m("indianoil", "Fuel", r"^indianoil|^iocl", "Indian Oil"),
    _m("bpcl", "Fuel", r"^bharatpetrol|^bpcl", "Bharat Petroleum"),
    _m("hpcl", "Fuel", r"^hindustanpetrol|^hpcl|^hpcfuel", "HP Petrol"),
    _m("shell", "Fuel", r"^shellindia|^shell$", "Shell"),
    _m("nayara", "Fuel", r"^nayara|^jiobp|^reliancebp", "Fuel station"),
    _m(
        "fuelstation",
        "Fuel",
        r"petroleum|fillingstation|fuelstation|petrolpump|servicestation|fuels$",
        "Fuel station",
    ),
    # --- bills -----------------------------------------------------------------------------------
    _m("jio", "Bills & recharges", r"^reliancejio|^jio(?!mart|hotstar|saavn|cinema|bp)", "Jio"),
    _m("airtel", "Bills & recharges", r"^airtel|^bhartiairtel|^bhartihexacom", "Airtel"),
    _m("vi", "Bills & recharges", r"^vodafone|^vodafoneidea|^vilimited", "Vi"),
    _m("bsnl", "Bills & recharges", r"^bsnl|^mtnl", "BSNL"),
    _m("dth", "Bills & recharges", r"^tataplay|^tatasky|^dishtv|^dthd|^videocond", "DTH"),
    _m(
        "broadband",
        "Bills & recharges",
        r"^actfibernet|^atriaconvergence|^hathway|^excitel|^tataplayfiber|^youbroadband",
        "Broadband",
    ),
    _m(
        "electricity",
        "Electricity & utilities",
        r"^bescom|^tatapower|^adanielectric|^bses|^msedcl|^mahadiscom|^tneb|^tangedco|^tsspdcl"
        r"|^apspdcl|^apepdcl|^cesc|^torrentpower|^uppcl|^pspcl|^kseb|^wbsedcl|^bestundertaking"
        r"|^dakshinharyana|^uttarharyana|^jvvnl|^avvnl|^mpmkvvcl|^cspdcl|electricity",
        "Electricity",
    ),
    _m(
        "gas",
        "Electricity & utilities",
        r"^mahanagargas|^indraprasthagas|^adanigas|^adanitotalgas|^gujaratgas|^gail|^bharatgas|^indanegas|^hpgas",
        "Gas",
    ),
    _m(
        "water",
        "Electricity & utilities",
        r"^bwssb|^delhijalboard|^djb|watersupply|watertax",
        "Water",
    ),
    _m("netflix", "Subscriptions", r"^netflix", "Netflix"),
    _m("spotify", "Subscriptions", r"^spotify", "Spotify"),
    _m("youtube", "Subscriptions", r"^youtube|^googleyoutube", "YouTube"),
    _m("prime", "Subscriptions", r"^amazonprime|^primevideo", "Amazon Prime"),
    _m(
        "hotstar",
        "Subscriptions",
        r"^hotstar|^jiohotstar|^disneyhotstar|^novidigital|^jiostar",
        "JioHotstar",
    ),
    _m("sonyliv", "Subscriptions", r"^sonyliv|^culvermax", "SonyLIV"),
    _m("zee5", "Subscriptions", r"^zee$|^zeefive|^zeeentertainment", "ZEE5"),
    _m(
        "apple-services",
        "Subscriptions",
        r"^applemedia|^applecom|^itunes|^appleservices",
        "Apple services",
    ),
    _m(
        "google",
        "Subscriptions",
        r"^googleplay|^googleone|^googlecloud|^googleindia|^googlestorage",
        "Google",
    ),
    _m("microsoft", "Subscriptions", r"^microsoft|^msft", "Microsoft"),
    _m("adobe", "Subscriptions", r"^adobe", "Adobe"),
    _m(
        "saas",
        "Subscriptions",
        r"^openai|^chatgpt|^github|^notion|^dropbox|^linkedin|^medium|^canva|^figma",
        "Software",
    ),
    _m("audible", "Subscriptions", r"^audible|^kindle", "Audible / Kindle"),
    _m("music", "Subscriptions", r"^jiosaavn|^saavn|^gaana|^wynk", "Music"),
    _m("timesprime", "Subscriptions", r"^timesprime|^timesinternet", "Times Prime"),
    # --- health and care -------------------------------------------------------------------------
    _m("apollo", "Health", r"^apollo", "Apollo"),
    _m(
        "pharmacy",
        "Health",
        r"^pharmeasy|^netmeds|^tatamg|^tataonemg|^onemg|^medplus|^truemeds|^wellnessforever|^frankross|pharmacy|chemist|medical(s|store|hall)",
        "Pharmacy",
    ),
    _m("practo", "Health", r"^practo", "Practo"),
    _m(
        "labs",
        "Health",
        r"^thyrocare|^drlal|^lalpath|^metropolis|^healthians|^redcliffe|diagnostic",
        "Lab tests",
    ),
    _m(
        "hospital",
        "Health",
        r"^fortis|^manipal|^maxhealth|^narayana|^cloudnine|^medanta|^aster|hospital|clinic|dental",
        "Hospital",
    ),
    _m(
        "fitness",
        "Fitness",
        r"^cultfit|^curefit|^cult$|^anytimefitness|^goldsgym|^fitpass|^healthifyme|fitness|^gym",
        "Fitness",
    ),
    _m("nykaa", "Personal care", r"^nykaa|^fsnecommerce", "Nykaa"),
    _m(
        "beauty",
        "Personal care",
        r"^purplle|^mamaearth|^honasa|^plum|^mcaffeine|^lakme|^jawedhabib|salon|^naturalssalon",
        "Personal care",
    ),
    _m(
        "urbancompany",
        "Household help",
        r"^urbancompany|^urbanclap|^housejoy|^snabbit|^pronto",
        "Urban Company",
    ),
    # --- insurance -------------------------------------------------------------------------------
    _m("lic", "Insurance", r"^lic$|^lifeinsurancecorp|^licofindia", "LIC"),
    _m(
        "insurers",
        "Insurance",
        r"^hdfclife|^hdfcergo|^iciciprudential|^icicipru|^icicilombard|^sbilife|^sbigeneral|^maxlife"
        r"|^axismaxlife|^tataaia|^tataaig|^bajajallianz|^bajajgeneral|^starhealth|^careinsurance"
        r"|^carehealth|^nivabupa|^maxbupa|^godigit|^digitinsurance|^acko|^policybazaar"
        r"|^adityabirlahealth|^adityabirlasunlife|^kotaklife|^reliancegeneral|^newindiaassurance"
        r"|^unitedindia|^nationalinsurance|^orientalinsurance|insurance",
        "Insurance",
    ),
    # --- learning and fun ------------------------------------------------------------------------
    _m(
        "edtech",
        "Education",
        r"^byjus|^thinkandlearn|^unacademy|^sortinghat|^udemy|^coursera|^upgrad|^vedantu"
        r"|^physicswallah|^simplilearn|^greatlearning|^duolingo|school|college|university|academy",
        "Education",
    ),
    _m(
        "movies",
        "Entertainment",
        r"^bookmyshow|^bigtree|^pvr|^inox|^cinepolis|^paytminsider|^district",
        "Movies and events",
    ),
    _m(
        "games",
        "Entertainment",
        r"^steam|^valve|^playstation|^sonyinteractive|^xbox|^dream$|^dreamsports|^sporta|^mobilepremier|^winzo",
        "Games",
    ),
    # --- family, gifts, giving -------------------------------------------------------------------
    _m("gifts", "Family & gifts", r"^fernsnpetals|^fnp|^igp|^archies|^giftstoindia", "Gifts"),
    _m(
        "donations",
        "Donations & religious",
        r"temple|mandir|gurudwara|gurdwara|church|masjid|^iskcon|^isckon|^ttd|^tirumala|^giveindia"
        r"|^ketto|^milaap|^akshayapatra|^cry$|^helpage|devasthan|sansthan|charitable|foundation$",
        "Donation",
    ),
    Builtin(
        "donation-remark", "Donations & religious", "remark", "pattern", r"donation|daan\b|\bpuja\b"
    ),
    # --- shops known by what they sell, after every named merchant -----------------------------
    # Local payees whose names say what they are ("… Dairy", cut to "… Dair" by UPI).
    _m(
        "word-grocery",
        "Groceries",
        r"dairy|dair$|milk|kirana|generalstore|provision|supermarket|grocer|vegetable|sabzi"
        r"|fruits?$|freshmart",
        None,
    ),
    _m(
        "word-snacks",
        "Snacks & drinks",
        r"baker|sweets|mithai|juice|teastall|chaiwala|icecream|namkeen",
        None,
    ),
    _m("word-dining", "Dining out", r"restaurant|dhaba|biryani|caterer|canteen|bhojanalay", None),
    _m("word-care", "Personal care", r"salon|parlour|parlor|unisex", None),
]

# What the built-in narration rules are called on screen.
LABELS = {
    "own-name": "your own name",
    "refund": "refunds and cashback",
    "card-bill-cred": "card bill paid through CRED",
    "card-bill-bank": "card bill paid from the bank",
    "card-bill-received": "card payment received",
    "cash-atm": "cash withdrawal",
    "interest-paid": "interest",
    "salary": "salary",
    "dividend": "dividend",
    "bank-charges": "bank charges",
    "tax": "tax payment",
    "mutual-funds": "mutual funds",
    "brokers": "broker",
    "deposits": "fixed and recurring deposits",
    "retirement": "PPF, NPS, EPF",
    "loan-emi": "loan EMI",
    "rent-remark": "UPI note says rent",
    "donation-remark": "UPI note says donation",
    "word-grocery": "shop name says dairy, kirana, grocer…",
    "word-snacks": "shop name says bakery, sweets, juice…",
    "word-dining": "shop name says restaurant, dhaba…",
    "word-care": "shop name says salon, parlour…",
}
