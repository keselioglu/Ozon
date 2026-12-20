"""Controlled vocabularies: Russian query modifiers, type nouns, colour families, fibre names.

Every table is written in surface words and stemmed at import with ru_text.stem, so the matching follows the same
normalisation as the query index (case, ё/е, inflection). A stem that lands in two different categories is a bug
(`lexicon_conflicts()` lists them; a test asserts there are none).

Categories a query word can fall in (retrieval.py checks each against the product facts):
  audience, maternity, family, fibre, fabric, colour, length, fit, rise, sleeve, season, occasion, decoration,
  pattern, motif, neckline, closure, feature, pack, component, plus_size, kids, claim, brand, function.
A Cyrillic word in none of them is "unverified" and rejects the query; a Latin word is a brand or foreign term and
rejects it too.
"""
from . import ru_text

# ---- function words (carry no product claim) ---------------------------------------------------------------------
FUNCTION_WORDS = {"для", "с", "со", "на", "в", "во", "и", "из", "под", "от", "по", "до", "к", "у", "или", "а", "без",
                  "выше", "ниже", "при", "одежда", "одежды"}

# ---- single-word modifiers: category -> value -> surface forms -------------------------------------------------------
_MODIFIERS = {
    "audience": {
        "women": ["женский", "женская", "женские", "женщин", "женщины", "девушек", "девушки", "дамский"],
        "men": ["мужской", "мужская", "мужские", "мужчин", "мужчины"],
        "adult": ["взрослый", "взрослые", "взрослая"],
        "unisex": ["унисекс"],
    },
    "kids": {
        "kids": ["девочка", "девочки", "девочек", "мальчик", "мальчиков", "детский", "детские", "детей", "подросток",
                 "подростковые", "подростков", "малыш", "малышей", "новорожденный", "новорожденных", "школьный",
                 "школьная", "ребенка", "садик", "утренник", "выписку", "выписка", "год", "года", "лет"],
    },
    "maternity": {
        "pregnancy": ["беременных", "беременная"],
        "postpartum": ["послеродовой", "послеродовые"],
        "nursing": ["кормления", "кормящих"],
        "mothers": ["мам", "мамы"],
    },
    "family": {"family": ["семейный", "семейные", "семья"]},
    "fibre": {
        "cotton": ["хлопок", "хлопковый", "хлопковые", "хб"],
        "wool": ["шерсть", "шерстяной", "шерстяные"],
        "cashmere": ["кашемир", "кашемировый"],
        "silk": ["шелк", "шелковый"],
        "viscose": ["вискоза", "вискозный"],
        "linen": ["лен", "льняной"],
        "polyester": ["полиэстер"],
        "acrylic": ["акрил", "акриловые"],
        "angora": ["ангора", "ангоровый"],
        "camel": ["верблюжий", "верблюжья"],
        "down": ["пуховый", "пух"],
        "natural": ["натуральный", "натуральные"],
    },
    "fabric": {
        "satin": ["атласный", "атлас", "сатин", "сатиновый"],
        "velvet": ["бархатный", "бархат"],
        "velour": ["велюровый", "велюр"],
        "fleece": ["флис", "флисовый"],
        "terry": ["махровый"],
        "leather": ["кожаный", "кожа", "экокожа", "экокожи"],
        "corduroy": ["вельветовый", "вельвет"],
        "denim": ["джинсовый", "джинс"],
        "jersey": ["трикотажный", "трикотаж"],
        "knit": ["вязаный", "вязка", "вязки"],
        "plush": ["плюшевый", "плюш"],
        "flannel": ["фланелевый"],
        "tweed": ["твидовый", "твид"],
        "chiffon": ["шифоновый", "шифон"],
        "tulle": ["фатин", "фатиновый"],
        "muslin": ["муслиновый", "муслин"],
        "suede": ["замшевый"],
        "lace": ["кружевной", "кружево", "кружева", "гипюровый"],
        "mesh": ["сетка", "сеточка", "сетчатый"],
        "rib": ["рубчик", "лапша"],
        "waffle": ["вафельный"],
        "lurex": ["люрекс"],
        "fur": ["мех", "меховой", "норка", "норковый"],
        "nylon": ["капроновый", "капрон"],
        "fine_knit": ["паутинка"],
        "brushed": ["начес", "начесом"],
        "thermal": ["термо", "термобелье"],
        "bolognese": ["болоневый", "болонья", "балоневые"],
        "jacquard": ["жаккардовый", "жаккард"],
    },
    "colour": {
        "white": ["белый", "белая", "белые"],
        "black": ["черный", "черная", "черные"],
        "red": ["красный", "красная", "красные"],
        "burgundy": ["бордовый", "бордовые", "бургунди"],
        "brown": ["коричневый", "коричневые"],
        "pink": ["розовый", "розовые"],
        "grey": ["серый", "серые"],
        "lightblue": ["голубой", "голубые"],
        "green": ["зеленый", "зеленые"],
        "emerald": ["изумрудный"],
        "gold": ["золотой", "золотистый", "золото"],
        "silver": ["серебристый", "серебряный"],
        "blue": ["синий", "синяя", "синие"],
        "beige": ["бежевый", "бежевые"],
        "yellow": ["желтый", "желтые"],
        "cream": ["молочный", "кремовый"],
        "purple": ["фиолетовый"],
        "orange": ["оранжевый"],
        "khaki": ["хаки"],
        "multi": ["цветной", "цветные", "разноцветные"],
    },
    "length": {
        "mini": ["мини"],
        "midi": ["миди"],
        "maxi": ["макси"],
        "short": ["короткий", "короткая", "короткие"],
        "long": ["длинный", "длинная", "длинные"],
        "elongated": ["удлиненный", "удлиненная"],
        "cropped": ["укороченный", "укороченная", "кроп"],
    },
    "fit": {
        "oversized": ["оверсайз"],
        "fitted": ["приталенный", "приталенное"],
        "bodycon": ["облегающий", "облегающее", "обтягивающий", "обтягивающее"],
        "loose": ["свободный", "свободные"],
        "wide": ["широкий", "широкие"],
        "straight": ["прямой", "прямые"],
        "flare": ["клеш"],
        "palazzo": ["палаццо"],
        "baggy": ["багги"],
        "pencil": ["карандаш"],
        "sheath": ["футляр"],
        "a_line": ["трапеция"],
        "tapered": ["зауженный", "зауженные"],
        "full": ["пышный", "пышная"],
        "peplum": ["баской", "баска"],
        "jogger": ["джоггеры", "джоггер"],
        "banana": ["бананы"],
        "skinny": ["скинни"],
        "corset": ["корсетный", "корсет"],
    },
    "season": {
        "winter": ["зимний", "зимние", "зима"],
        "summer": ["летний", "летние"],
        "warm": ["теплый", "теплые"],
        "insulated": ["утепленный", "утепленные"],
        "midseason": ["демисезонный"],
        "autumn": ["осенний"],
        "spring": ["весенний", "весна"],
    },
    "occasion": {
        "evening": ["вечерний", "вечернее"],
        "festive": ["праздничный", "праздничное"],
        "dressy": ["нарядный", "нарядное"],
        "new_year": ["новогодний", "новогоднее", "новогодняя", "новогодние"],
        "home": ["домашний", "домашние", "дом", "дома"],
        "sport": ["спортивный", "спортивные", "спорт", "фитнес", "фитнеса", "йога", "йоги", "тренировок",
                  "тренировки", "зал"],
        "classic": ["классический", "классическое"],
        "office": ["офисный", "офисное", "деловой", "деловое"],
        "casual": ["повседневный", "повседневное"],
        "beach": ["пляжный", "пляжное"],
        "wedding": ["свадебный", "свадьба", "свадьбу"],
        "prom": ["выпускной", "выпускное"],
        "cocktail": ["коктейльный", "коктейльное"],
        "carnival": ["карнавальный", "карнавальное"],
        "medical": ["медицинский", "медицинские", "хирургический"],
        "work": ["рабочий", "рабочие", "спецодежда"],
        "night": ["ночной", "ночная", "ночные"],
        "ski": ["горнолыжный", "лыжный", "сноуборд", "сноубордический"],
        "ballroom": ["бальное", "бальный"],
        "corporate": ["корпоратив"],
        "y2k": ["у2к"],
        "gothic": ["готический"],
        "costume": ["гусарский", "генеральский", "цыганский", "мусульманский", "латина", "русский", "народный"],
    },
    "decoration": {
        "sequins": ["пайетки", "пайетками", "паетками", "паетки"],
        "glitter": ["блестки", "блестками"],
        "sparkle": ["блестящий", "блестящее", "блестящие"],
        "rhinestones": ["стразы", "стразами"],
        "embroidery": ["вышивка", "вышивкой"],
        "beads": ["бисер", "бисером", "бусины"],
        "fringe": ["бахрома", "бахромой"],
        "ruffles": ["рюши", "рюшами"],
        "flounce": ["волан", "воланом"],
        "hood": ["капюшон", "капюшоном"],
        "zip": ["молния", "молнии", "молнией", "замок", "полузамок"],
        "buttons": ["пуговицы", "пуговицах"],
        "pockets": ["карман", "карманами"],
        "slit": ["разрез", "разрезом"],
        "straps": ["бретельки", "бретельках", "лямки", "лямках"],
        "ties": ["завязки", "завязками"],
        "belt": ["пояс", "поясом", "ремень", "ремнем"],
        "drape": ["драпировка", "драпировкой"],
        "pleats": ["плиссе", "плиссированная"],
        "open": ["открытый", "открытой", "открытыми"],
        "sheer": ["прозрачный", "прозрачная"],
        "push_up": ["пушап"],
        "cups": ["чашки", "чашками"],
        "compression": ["компрессионный", "компрессионные", "утягивающий", "утягивающие", "утяжка", "корректирующий"],
        "heated": ["подогрев", "подогревом"],
    },
    "pattern": {
        "print": ["принт", "принтом"],
        "any": ["рисунок", "рисунком", "узор", "узором"],
        "lettering": ["надпись", "надписью", "надписями"],
        "stripes": ["полоска", "полоску", "полосатый"],
        "check": ["клетка", "клетку"],
        "polka": ["горошек", "горох"],
        "leopard": ["леопардовый"],
        "funny": ["прикол", "прикольный", "прикольные", "смешной", "смешные", "мем"],
    },
    "motif": {
        "bear": ["медведь", "медведем", "медвежонок"],
        "deer": ["олень", "оленем", "оленями"],
        "snowflake": ["снежинка", "снежинками"],
        "christmas_character": ["снеговик", "гринч", "снегурочка", "эльф", "гном", "гномик", "сантаклаус", "санта",
                                "елка", "елочка", "щелкунчик"],
        "character": ["стич", "халк", "майнкрафт", "роблокс", "смешарики", "эльза", "алладин", "русалка", "пират",
                      "принцесса", "богатырь", "разбойник", "ведьма", "клоун", "доктор", "полицейский", "пилот",
                      "пехота", "спецназ", "супергерой", "хантрикс", "пивозавр", "стелла"],
        "animal": ["зайчик", "заяц", "котик", "кошка", "кошачий", "лиса", "лисичка", "слоник", "динозавр", "паук",
                   "пингвин", "крыса", "волк", "белка", "белочка", "овечка", "собачий", "рыбка", "мышь", "лапки",
                   "курица"],
        "heart": ["сердечко", "сердечками"],
        "star": ["звездочка", "звездочками"],
    },
    "neckline": {
        "high_neck": ["горлом", "горло"],
        "halter": ["халтер"],
        "neckline": ["вырез", "вырезом", "декольте"],
        "collar": ["воротник", "воротником"],
    },
    "feature": {
        "seamless": ["бесшовный", "бесшовные", "бесшовное"],
        "breathable": ["дышащий", "дышащие"],
        "stretch": ["стрейч", "эластичный", "эластичные"],
        "soft": ["мягкий", "мягкие"],
        "elastic": ["резинка", "резинке", "резинкой"],
    },
    "pack": {
        "pack": ["набор", "наборы", "комплект", "комплекты", "упаковка"],
        "pairs": ["пар", "пары", "пара"],
        "pieces": ["шт", "штук"],
        "two_piece": ["двойка"],
        "three_piece": ["тройка"],
    },
    "plus_size": {"plus_size": ["размер", "размеры", "размеров"]},
    "claim": {
        "sexy": ["сексуальный", "сексуальное"],
        "pretty": ["красивый", "красивое", "милый", "милые"],
        "new": ["новый", "новые", "новинка"],
        "sale": ["распродажа", "скидка"],
        "gift": ["подарок", "подарочный", "подарки"],
        "plain_quality": ["качественный", "дешевый", "недорогой"],
        "order": ["заказ", "озон", "турция", "турецкий", "корейский", "китайский", "ссср"],
        "big": ["большой", "большие", "крупный", "маленький"],
    },
}

# Nouns of other garments: allowed only as verified components of a set, never as the product itself.
COMPONENT_NOUNS = {
    "shorts": ["шорты", "шортами", "шортиками", "шортики"],
    "trousers": ["брюки", "брюками", "штаны", "штанами", "брючный"],
    "skirt": ["юбка", "юбкой"],
    "top": ["топ", "топом"],
    "tshirt": ["футболка", "футболкой"],
    "tank": ["майка", "майкой"],
    "shirt_top": ["рубашка", "рубашкой"],
    "long_top": ["кофта", "кофтой", "лонгслив"],
    "jacket": ["жакет", "жакетом", "пиджак", "пиджаком"],
    "scarf": ["шарф", "шарфом"],
    "hat": ["шапка", "шапкой"],
    "robe": ["халат", "халатом"],
    "bra": ["бюстгальтер", "лифчик", "бра"],
    "socks": ["носки", "носками"],
    "briefs": ["трусы", "трусиками"],
    "leggings": ["лосины", "леггинсы", "легинсы"],
    "vest": ["жилет", "жилетом"],
    "slippers": ["тапочки"],
    "mask": ["маска"],
}

# Product nouns per local type key (rulebook T-keys). Plain = the product itself; conditional = only with the fact
# named (e.g. "бомбер" only for a verified bomber jacket). A noun of another type in a query is a component or
# another product (see COMPONENT_NOUNS / OTHER_PRODUCT_NOUNS).
TYPE_NOUNS = {
    "T041": {"plain": ["боди"], "conditional": {}},
    "T044": {"plain": ["гольфы", "носки", "носочки"], "conditional": {}},
    "T050": {"plain": ["трусы", "трусики"],
             "conditional": {"cut:boxer": ["боксеры", "боксеров"], "cut:brief": ["слипы", "слип"],
                             "cut:brazilian": ["бразилиана", "бразильяна", "бразилианы"],
                             "cut:thong": ["стринги", "стринг"], "cut:tanga": ["танга"]}},
    "T055": {"plain": ["носки", "носочки"], "conditional": {"length:knee": ["гольфы"], "length:over_knee": ["гольфы"]}},
    "T067": {"plain": ["трусы", "трусики"],
             "conditional": {"cut:boxer": ["боксеры", "боксеров"], "cut:brief": ["слипы", "слип"],
                             "cut:brazilian": ["бразилиана", "бразильяна", "бразилианы"],
                             "cut:thong": ["стринги", "стринг"], "cut:tanga": ["танга"]}},
    "T071": {"plain": ["блузка", "блуза"], "conditional": {}},
    "T073": {"plain": ["бомбер", "куртка"], "conditional": {}},
    "T075": {"plain": ["брюки", "штаны"], "conditional": {"fit:jogger": ["джоггеры"]}},
    "T097": {"plain": ["комплект"], "conditional": {"set:two_plus": ["костюм", "костюмы"]}},
    "T102": {"plain": ["куртка"], "conditional": {"cut:bomber": ["бомбер"]}},
    "T116": {"plain": ["пиджак", "жакет", "блейзер"], "conditional": {}},
    "T117": {"plain": ["пижама", "пижамы", "пижамный"], "conditional": {}},
    "T118": {"plain": ["платье", "платья"], "conditional": {}},
    "T128": {"plain": ["рубашка"], "conditional": {}},
    "T130": {"plain": ["свитер", "джемпер", "пуловер"], "conditional": {}},
    "T133": {"plain": ["топ"], "conditional": {}},
    "T144": {"plain": ["шорты", "шортики"], "conditional": {}},
    "T147": {"plain": ["юбка"], "conditional": {}},
}

# Nouns of products we never are (a query built on them is another product).
OTHER_PRODUCT_NOUNS = ["халат", "сорочка", "ночнушка", "комбинезон", "водолазка", "кардиган", "туника", "пальто",
                       "пуховик", "парка", "аляска", "ветровка", "сарафан", "лосины", "легинсы", "леггинсы",
                       "футболка", "майка", "кофта", "лонгслив", "толстовка", "худи", "свитшот", "жилет",
                       "купальник", "плавки", "бюстгальтер", "лифчик", "колготки", "чулки", "гетры", "пеньюар",
                       "комбинация", "корсет", "кимоно", "накидка", "болеро", "плед", "тапочки", "шапка", "шарф",
                       "сумка", "балаклава", "кигуруми", "бриджи", "бермуды", "джинсы", "подъюбник", "подтяжки",
                       "намазник", "семейники", "термобелье", "трусы", "носки", "юбка", "брюки", "штаны", "шорты",
                       "платье", "рубашка", "блузка", "блуза", "топ", "пиджак", "жакет", "блейзер", "куртка",
                       "бомбер", "свитер", "джемпер", "пуловер", "пижама", "боди", "костюм", "комплект", "гольфы",
                       "боксеры", "слипы", "стринги", "бразилиана", "танга"]

# Two-word phrases read together (first stem, second stem) -> (category, value). Checked before single words.
_BIGRAMS = [
    (("высокий", "посадка"), ("rise", "high")),
    (("высокой", "посадкой"), ("rise", "high")),
    (("низкий", "посадка"), ("rise", "low")),
    (("низкой", "посадкой"), ("rise", "low")),
    (("средний", "посадка"), ("rise", "mid")),
    (("высокой", "талией"), ("rise", "high")),
    (("длинный", "рукав"), ("sleeve", "long")),
    (("длинным", "рукавом"), ("sleeve", "long")),
    (("короткий", "рукав"), ("sleeve", "short")),
    (("коротким", "рукавом"), ("sleeve", "short")),
    (("без", "рукавов"), ("sleeve", "sleeveless")),
    (("объемными", "рукавами"), ("sleeve", "puff")),
    (("пышными", "рукавами"), ("sleeve", "puff")),
    (("а", "силуэт"), ("fit", "a_line")),
    (("большие", "размеры"), ("plus_size", "plus_size")),
    (("большого", "размера"), ("plus_size", "plus_size")),
    (("новый", "год"), ("occasion", "new_year")),
    (("дед", "мороз"), ("motif", "christmas_character")),
    (("хелло", "китти"), ("motif", "character")),
    (("гарри", "поттер"), ("motif", "character")),
    (("летучая", "мышь"), ("motif", "animal")),
    (("выше", "колена"), ("length", "over_knee")),
    (("до", "колена"), ("length", "knee")),
    (("ниже", "колена"), ("length", "below_knee")),
    (("в", "пол"), ("length", "maxi")),
    (("открытой", "спиной"), ("decoration", "open")),
    (("без", "начеса"), ("fabric", "unbrushed")),
    (("без", "бретелек"), ("decoration", "strapless")),
    (("повседневной", "носки"), ("occasion", "casual")),
    (("ежедневной", "носки"), ("occasion", "casual")),
    (("круглым", "вырезом"), ("neckline", "round")),
    (("круглый", "вырез"), ("neckline", "round")),
    (("клиновидным", "вырезом"), ("neckline", "v")),
    (("драпированным", "вырезом"), ("neckline", "cowl")),
    (("воротником", "халтер"), ("neckline", "halter")),
    (("рубашечным", "воротником"), ("neckline", "collar")),
]
# Pairs read together even with one function word between them ("пояс на резинке").
_GAP_BIGRAMS = [
    (("пояс", "резинке"), ("feature", "elastic")),
    (("эластичный", "пояс"), ("feature", "elastic")),
    (("поясной", "резинкой"), ("feature", "elastic")),
    (("эластичная", "резинка"), ("feature", "elastic")),
    (("искусственный", "мех"), ("fabric", "faux_fur")),   # bare "мех" stays real fur (never verified)
    (("короткие", "разрезы"), ("decoration", "slit")),
    (("короткими", "разрезами"), ("decoration", "slit")),
    (("рукава", "короткие"), ("sleeve", "short")),
    (("рукава", "длинные"), ("sleeve", "long")),
    (("брюки", "резинке"), ("feature", "elastic")),
]
# Surface forms that look like a modifier but are another word ("длина" = length, not "длинный").
SURFACE_FUNCTION = {"длина", "длины", "длину", "длиной", "длине", "носке",   # "удобна в носке" = in wear
                    # "лётный" (flight) folds to "летн-" like "летний" (summer); the endings differ
                    "летный", "летная", "летное", "летные", "летного", "летной", "летную", "летным", "летными",
                    "летных"}
# Word pairs that look like a claim but are not one ("время года" = season, not an age; "к коже" = to the skin).
NEUTRAL_PAIRS = [("время", "года"), ("времени", "года"), ("к", "коже"), ("для", "кожи"), ("по", "коже"),
                 ("швы", "принцессы"), ("швами", "принцессами"), ("шов", "принцесса")]   # princess seams
# Copy only: types whose "пояс" is the waistband (not a belt); hosiery, whose "резинка" is the knitted top.
WAISTBAND_TYPES_RU = {"брюки", "шорты", "юбка", "леггинсы", "джинсы", "пижама", "комплект", "костюм", "трусы",
                      "бриджи", "джоггеры", "комбинезон"}
# Copy only: a singular "вырез" is the neckline every top has; plural "вырезы" (cut-outs) stays a claim.
NECKLINE_SINGULAR = {"вырез", "выреза", "вырезе", "вырезом"}
# Fibre words in adjective form claim the garment is made of that fibre (main fibre needed even in copy).
FIBRE_ADJECTIVES = ["хлопковый", "хлопковые", "шерстяной", "шерстяные", "кашемировый", "шелковый", "вискозный",
                    "льняной", "акриловые", "ангоровый", "верблюжий", "верблюжья", "пуховый"]

# Words whose meaning depends on the product (resolved in retrieval.py with the facts).
AMBIGUOUS = {
    "высокий": "high", "высокие": "high", "высокая": "high", "высоким": "high",
    "низкий": "low", "низкие": "low", "низкая": "low",
    "посадка": "rise_word", "посадкой": "rise_word",
    "рукав": "sleeve_word", "рукавом": "sleeve_word", "рукавами": "sleeve_word",
    "колена": "knee_word", "пол": "floor_word",
}


def _stem_map():
    out = {}
    for cat, values in _MODIFIERS.items():
        for value, words in values.items():
            for w in words:
                for s in ru_text.stems(w):
                    out.setdefault(s, set()).add((cat, value))
    for value, words in COMPONENT_NOUNS.items():
        for w in words:
            for s in ru_text.stems(w):
                out.setdefault(s, set()).add(("component", value))
    return out


MODIFIER_STEMS = _stem_map()
FUNCTION_STEMS = {ru_text.stem(w) for w in FUNCTION_WORDS}
BIGRAM_STEMS = {(ru_text.stem(a), ru_text.stem(b)): cv for (a, b), cv in _BIGRAMS}
GAP_BIGRAM_STEMS = {(ru_text.stem(a), ru_text.stem(b)): cv for (a, b), cv in _GAP_BIGRAMS}
FIBRE_ADJECTIVE_STEMS = {ru_text.stem(w) for w in FIBRE_ADJECTIVES}
NEUTRAL_PAIR_NORMS = {(ru_text.normalize(a), ru_text.normalize(b)) for a, b in NEUTRAL_PAIRS}
AMBIGUOUS_STEMS = {ru_text.stem(w): v for w, v in AMBIGUOUS.items()}
OTHER_PRODUCT_STEMS = {s for w in OTHER_PRODUCT_NOUNS for s in ru_text.stems(w)}


def type_nouns(type_key, rules=None):
    """(plain stems, {condition: stems}) for a local type key. Unknown keys fall back to the rulebook's type_ru and
    preferred noun (so a new type still searches)."""
    spec = TYPE_NOUNS.get(type_key)
    if spec is None:
        words = []
        if rules is not None and type_key in rules.types:
            t = rules.types[type_key]
            words = [t.get("type_ru") or "", t.get("preferred_noun_ru") or ""]
        plain = {s for w in words for s in ru_text.stems(w) if s not in FUNCTION_STEMS}
        return plain, {}
    plain = {s for w in spec["plain"] for s in ru_text.stems(w)}
    cond = {c: {s for w in ws for s in ru_text.stems(w)} for c, ws in spec["conditional"].items()}
    return plain, cond


def lexicon_conflicts():
    """Stems that belong to two different categories (other than component vs product noun)."""
    bad = {}
    for s, cvs in MODIFIER_STEMS.items():
        cats = {c for c, _ in cvs}
        if len(cvs) > 1 and not (len(cats) == 1 and cats <= {"component"}):
            bad[s] = sorted(cvs)
    return bad


# ---- colour families ------------------------------------------------------------------------------------------------
# Supplier colour words (English M&S names, Turkish H&M names, Turkish URL words) -> family.
SUPPLIER_COLOURS = {
    "black": "black", "siyah": "black", "white": "white", "beyaz": "white", "ivory": "cream", "krem": "cream",
    "cream": "cream", "ecru": "cream", "ekru": "cream", "off white": "cream", "green": "green", "yesil": "green",
    "navy": "navy", "lacivert": "navy", "koyu mavi": "navy", "dark blue": "navy", "midnight navy": "navy",
    "blue": "blue", "mavi": "blue", "light blue": "lightblue", "acik mavi": "lightblue",
    "burgundy": "burgundy", "bordo": "burgundy", "red": "red", "kirmizi": "red", "grey": "grey", "gray": "grey",
    "gri": "grey", "charcoal": "grey", "pink": "pink", "pembe": "pink", "toz pembe": "pink", "beige": "beige",
    "bej": "beige", "acik bej": "beige", "brown": "brown", "kahverengi": "brown", "koyu kahverengi": "brown",
    "toprak rengi": "brown", "gold": "gold", "altin rengi": "gold", "altin": "gold", "silver": "silver",
    "gumus": "silver", "khaki": "khaki", "haki": "khaki", "acik haki": "khaki", "yellow": "yellow", "sari": "yellow",
    "purple": "purple", "mor": "purple", "orange": "orange", "turuncu": "orange", "mole": None,
    "bright green": "green", "gul kurusu": "pink",
}
# Supplier words that name a pattern inside a colour name ("Koyu mavi/Kareli").
SUPPLIER_COLOUR_PATTERNS = {"kareli": "check", "cizgili": "stripes", "desenli": "patterned", "cicekli": "floral",
                            "puantiyeli": "polka", "mix": "multi", "check": "check", "stripe": "stripes"}
# Which query colour words a product colour family supports.
COLOUR_SUPPORTS = {
    "black": {"black"}, "white": {"white"}, "cream": {"cream"}, "green": {"green"}, "navy": {"blue"},
    "blue": {"blue"}, "lightblue": {"lightblue"}, "burgundy": {"burgundy"}, "red": {"red"}, "grey": {"grey"},
    "pink": {"pink"}, "beige": {"beige"}, "brown": {"brown"}, "gold": {"gold"}, "silver": {"silver"},
    "khaki": {"khaki"}, "yellow": {"yellow"}, "purple": {"purple"}, "orange": {"orange"}, "emerald": {"emerald", "green"},
    "multi": {"multi"},
}
# Russian shade names for 10097 when the rulebook's translations have no row (house table, lower precedence).
HOUSE_SHADES = {
    "black": "чёрный", "white": "белый", "cream": "кремовый", "green": "зелёный", "navy": "тёмно-синий",
    "blue": "синий", "lightblue": "голубой", "burgundy": "бордовый", "red": "красный", "grey": "серый",
    "pink": "розовый", "beige": "бежевый", "brown": "коричневый", "gold": "золотистый", "silver": "серебристый",
    "khaki": "хаки", "yellow": "жёлтый", "purple": "фиолетовый", "orange": "оранжевый",
}
HOUSE_SHADE_MODIFIERS = {"light": "светло-", "acik": "светло-", "dark": "тёмно-", "koyu": "тёмно-",
                         "bright": "ярко-"}

# ---- fibres -------------------------------------------------------------------------------------------------------
# Turkish/English fibre words (ASCII-folded) -> canonical fibre.
FIBRES = {
    "pamuk": "cotton", "cotton": "cotton", "polyester": "polyester", "viskon": "viscose", "viskoz": "viscose",
    "viskos": "viscose", "viscose": "viscose", "poliamid": "polyamide", "polyamid": "polyamide",
    "polyamide": "polyamide", "naylon": "nylon", "elastan": "elastane", "elastane": "elastane", "yun": "wool",
    "yeni yun": "wool", "wool": "wool", "modal": "modal", "akrilik": "acrylic", "akril": "acrylic",
    "acrylic": "acrylic", "keten": "linen", "linen": "linen", "ipek": "silk", "silk": "silk", "kasmir": "cashmere",
    "cashmere": "cashmere", "liyosel": "lyocell", "lyocell": "lyocell", "metalik": "metallic", "lurex": "metallic",
}
# Canonical fibre -> Ozon dictionary value name (4496 / 4309), looked up in the schema; never invented.
FIBRE_RU = {"cotton": "Хлопок", "polyester": "Полиэстер", "viscose": "Вискоза", "polyamide": "Полиамид",
            "elastane": "Эластан", "wool": "Шерсть", "modal": "Модал", "acrylic": "Акрил", "linen": "Лён",
            "silk": "Шелк", "nylon": "Нейлон", "cashmere": "Кашемир"}
# Russian fibre words for copy checks (genitive forms included) -> canonical fibre.
FIBRE_WORDS_RU = {"хлопок": "cotton", "хлопка": "cotton", "хлопковый": "cotton", "полиэстер": "polyester",
                  "полиэстера": "polyester", "вискоза": "viscose", "вискозы": "viscose", "полиамид": "polyamide",
                  "полиамида": "polyamide", "эластан": "elastane", "эластана": "elastane", "шерсть": "wool",
                  "шерсти": "wool", "модал": "modal", "модала": "modal", "акрил": "acrylic", "акрила": "acrylic",
                  "лен": "linen", "льна": "linen", "шелк": "silk", "шелка": "silk", "кашемир": "cashmere"}

# Brand words never allowed in 4191 and never from another brand in 4180 (folded/lowercase).
OUR_BRANDS = {"M&S": "Marks & Spencer", "H&M": "H&M"}
BRAND_WORDS = ["marks", "spencer", "h&m", "hm", "per una", "autograph", "goodmove", "jaeger", "m&s", "lycra",
               "staynew", "cool comfort", "пер уна", "автограф", "гудмув", "джегер", "маркс", "спенсер", "лайкра"]
