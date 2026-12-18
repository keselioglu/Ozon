"""
Russian for every Turkish text on the size charts (size_guides.py, owner 2026-12-18). Written and checked by hand
from the M&S size chart page and H&M's size guide service, never machine-translated: a text missing here is
reported by size_guides.py ("untranslated: ...") and its chart is not drawn until it is added.

Keys are the source texts after size_guides.tidy_value() (no " cm" in values, "8–10" ranges); lookups ignore
case and repeated spaces. Values that are only sizes or numbers (XS, 40–42, 66–74, 29", 3XL/L, EUR) need no
translation (needs_translation()).
"""
import re

SUBTITLE = "Мерки тела в сантиметрах"


class Untranslated(Exception):
    def __init__(self, texts):
        super().__init__(f"{len(texts)} text(s) without a Russian translation: {texts[:5]}")
        self.texts = list(texts)


CATEGORY_RU = {
    "Blouse": "Блузки", "Shirt": "Рубашки", "Top": "Топы", "T-Shirt": "Футболки", "Sweater": "Свитеры и джемперы",
    "Sweatshirt": "Свитшоты", "Hoodie": "Худи", "Cardigan": "Кардиганы", "Tank Top": "Майки", "Waistcoat": "Жилеты",
    "Polo": "Поло", "Jacket": "Куртки", "Coat": "Пальто", "Down Jacket": "Пуховики", "Parka": "Парки",
    "Blazer": "Пиджаки и блейзеры", "Windbreaker": "Ветровки", "Trousers": "Брюки", "Jeans": "Джинсы",
    "Leggings": "Леггинсы", "Shorts": "Шорты", "Skirt": "Юбки", "Dress": "Платья", "Jumpsuit": "Комбинезоны",
    "Dungarees": "Полукомбинезоны", "Pajama": "Пижамы", "Nightgown": "Ночные сорочки", "Underwear": "Трусы",
    "Underwear Set": "Комплекты трусов", "Shapewear": "Корректирующее бельё", "Underskirt": "Подъюбники",
    "Socks": "Носки", "Bodysuit": "Боди", "Swimwear": "Купальники", "Swim Shorts": "Плавки и низ купальника",
    "Clothing Set": "Комплекты одежды", "Poncho": "Пончо", "Bra": "Бюстгальтеры", "Tights": "Колготки",
    "Pareo": "Парео",
}
GENDER_WORD = {"women": "Женщины", "men": "Мужчины"}


def chart_title(brand, gender, label):
    return f"{GENDER_WORD.get(gender, gender)} · {CATEGORY_RU.get(label, label)}"


# Under the logo (owner 2026-12-18: "under that write sth like Marks and spencer collection size chart"); brand
# names stay in Latin letters, as on Ozon's brand attribute.
BRAND_NAME = {"M&S": "Marks & Spencer", "H&M": "H&M"}


def collection_line(brand):
    return f"Таблица размеров коллекции {BRAND_NAME.get(brand, brand)}"


TRANSLATIONS = {
    # --- M&S: column headings ---
    "BEDEN": "Размер",
    "Beden": "Размер",
    "BEDEN (İNGİLTERE)": "Размер (Великобритания)",
    "AVRUPA BEDENİ": "Размер (Европа)",
    "GÖĞÜS": "Обхват груди, см",
    "BEL": "Обхват талии, см",
    "BASEN": "Обхват бёдер, см",
    "Göğüs": "Обхват груди, см",
    "Bel": "Обхват талии, см",
    "Basen": "Обхват бёдер, см",
    "GÖĞÜS (cm)": "Обхват груди, см",
    "BEL (cm)": "Обхват талии, см",
    "BASEN (cm)": "Обхват бёдер, см",
    "Göğüs (cm)": "Обхват груди, см",
    "Bel (cm)": "Обхват талии, см",
    "Boyun Çevresi (İNGİLTERE)": "Обхват шеи (Великобритания)",
    "Boyun Çevresi (cm)": "Обхват шеи, см",
    "Kol Boyu (cm)": "Длина рукава, см",
    "BEDEN (İNGİLTERE - inç)": "Размер (Великобритания)",
    "BEL ÖLÇÜSÜ (cm)": "Обхват талии, см",
    "Paça Boyu": "Длина брюк",
    "Paça boyu (İngiltere)": "Длина брюк (Великобритания, дюймы)",
    "İç bacak uzunluğu (cm)": "Длина по внутреннему шву, см",
    "Ayakkabı bedeni (İngiltere)": "Размер обуви (Великобритания)",
    "Ayakkabı bedeni (Avrupa)": "Размер обуви (Европа)",
    "Üst": "Верх",
    "Alt": "Низ",
    # --- M&S: values ---
    "Extra Short": "Очень короткая",
    "Short/Petite": "Короткая",
    "Regular": "Стандартная",
    "Long": "Длинная",
    "Extra Long": "Очень длинная",
    # --- M&S: how to measure ---
    "İç bacak uzunluğu": "Длина по внутреннему шву",
    "Boyun çevresi": "Обхват шеи",
    "Kol altlarından göğsünüzün en geniş yerine yatay bir çizgi oluşturacak şekilde ölçünüz.":
        "Измерьте горизонтально под мышками по самой выступающей части груди.",
    "Bel kıvrımlarınızın etrafını ölçünüz.": "Измерьте по линии талии, в самом узком месте.",
    "Ayaklarınız bitişik pozisyondayken kalçanızın en geniş yerini ölçünüz.":
        "Встаньте, сомкнув ноги, и измерьте бёдра в самом широком месте.",
    "Çıplak ayakla bacağınız üst iç kısmından topuğunuzun içine kadar ölçünüz.":
        "Босиком измерьте ногу по внутренней стороне от паха до пятки.",
    "Yakanın oturduğu boyun çevrenizi ölçün.": "Измерьте обхват шеи там, где проходит воротник.",
    "Mezurayı koltuk altlarınıza denk gelicek şekilde göğsünüzün en geniş bölgesinden ölçün.":
        "Измерьте грудь в самом широком месте, лента проходит под мышками.",
    "Doğal bel genişliğinizi ölçün.": "Измерьте талию по её естественной линии.",
    "Pantolon ağından, paçanızın ayakkabınızda denk gelmesini istediğiniz yere kadar ölçün.":
        "Измерьте от шагового шва до точки на обуви, где должна заканчиваться брючина.",
    # --- M&S: notes ---
    ("Kıyafetleriniz yerine, vücudunuzun ölçüsünü almak size daha doğru sonuçlar verecektir. Beden "
     "kılavuzunda belirtilen ölçüler vücut ölçüleri olup, giysi ölçüleri değildir."):
        "Снимайте мерки с тела, а не с одежды: в таблице указаны мерки тела, а не размеры изделия.",
    ("Kadın giyim bedenlerimiz yukarıdaki vücut ölçülerine uyacak şekilde tasarlanmıştır. Giysilerin kalıbı, "
     "kesim, model ve kumaşa göre değişkenlik gösterebilir."):
        "Женская одежда рассчитана на указанные мерки тела. Посадка может отличаться в зависимости от кроя, "
        "модели и ткани.",
    "*Pantolon iç bacak uzunlukları modele göre değişkenlik gösterebilir.":
        "*Длина по внутреннему шву может отличаться в зависимости от модели.",
    "*Pantolon paça boyları modele göre değişkenlik gösterebilir.":
        "*Длина брюк может отличаться в зависимости от модели.",
    "Bedenler boyun ölçümüne göre belirlenir, standart S, M, L boyutlamamıza göre değil.":
        "Размер рубашки определяется по обхвату шеи, а не по стандартной сетке S, M, L.",
}

# --- H&M (size guide service) ---
TRANSLATIONS.update({
    "Normal": "Обычная длина",
    "Uzun": "Удлинённые модели",
    "Kısa": "Укороченные модели",
    "Bel cm": "Обхват талии, см",
    "Alt kalça cm": "Обхват бёдер, см",
    "Kalça cm": "Обхват бёдер, см",
    "Göğüs cm": "Обхват груди, см",
    "İç bacak boyu cm": "Длина по внутреннему шву, см",
    "Boy cm": "Рост, см",
    "Alt Kalça": "Обхват бёдер",
    "Kalça": "Обхват бёдер",
    "İç bacak boyu": "Длина по внутреннему шву",
    "Beden": "Размер",
    "Kol boyu cm": "Длина рукава, см",
    "Boyun çizgisi cm": "Обхват шеи, см",
    "Ayak uzunluğu cm": "Длина стопы, см",
    "Eklem çevresi cm": "Обхват стопы, см",
    "Baldır çevresi, en geniş nokta cm": "Обхват икры в самом широком месте, см",
    # steps (size_guides.hm_chart drops a leading "Bel: " and the maternity remark)
    "Kol uzunluğu": "Длина рукава",
    "Boyun": "Обхват шеи",
    "Belini en dar kısmından ölç.": "Измерьте талию в самом узком месте.",
    "Kalça ölçümünü alt kalça bölgesinin en geniş yerinden yap.": "Измерьте обхват бёдер в самом широком месте.",
    "Alt kalçanı kalçanın en dolgun kısmında ölç.": "Измерьте обхват бёдер по самой выступающей части.",
    "Alt kalçanı kalçanın en dolgun kısmında ölç": "Измерьте обхват бёдер по самой выступающей части.",
    "İç bacak kasıktan yere kadar ölçülür": "Длина по внутреннему шву измеряется от паха до пола.",
    "İç bacak uzunluğu, bacağın üst iç kısmından yere kadar ölçülür.":
        "Длина по внутреннему шву измеряется от верхней внутренней части ноги до пола.",
    "Sana tam oturan bir sütyen giyerken göğsünü en geniş kısmından ölç.":
        "Наденьте хорошо сидящий бюстгальтер и измерьте обхват груди по самым выступающим точкам.",
    "Göğsünü en geniş kısımdan ölç.": "Измерьте обхват груди в самом широком месте.",
    "Omuzdan bileğe kadar ölç.": "Измерьте от плеча до запястья.",
    "Omuz noktandan bileğine kadar ölç.": "Измерьте от плечевой точки до запястья.",
    "Kravat/papyon takarken mükemmel gömlek bedenini bulmak için boyun hattını ölç. Yakanın tam oturması gerekir.":
        "Чтобы подобрать рубашку под галстук или бабочку, измерьте обхват шеи у основания. Воротник должен "
        "сидеть точно по шее.",
    # footwear guide (H&M socks)
    "Kâğıdı yerleştir": "Положите лист бумаги",
    ("Bir kâğıt parçasını, kısa kenarı düz bir kenara (örneğin bir duvar) gelecek şekilde düz ve sert bir yüzeye "
     "(örneğin zemin) yerleştir."):
        "Положите лист бумаги на ровную твёрдую поверхность (например, на пол) короткой стороной вплотную к "
        "ровному краю (например, к стене).",
    "Ayağı Yerleştir": "Поставьте ногу",
    ("Ayağını kâğıdın üzerine yerleştir, topuğunun duvara dayandığından emin ol, ağırlığın ölçtüğün ayağın "
     "üzerinde olmalıdır."):
        "Встаньте на бумагу так, чтобы пятка упиралась в стену; вес тела должен приходиться на измеряемую ногу.",
    "Ayak izi": "Обведите стопу",
    "Bir kurşun kalem kullanarak 90 derecelik açıyla tüm ayağın etrafını çiz. Diğer ayakta da tekrarla.":
        "Обведите всю стопу карандашом, держа его под углом 90 градусов. Повторите для другой ноги.",
    "Ayak uzunluğunu ölç": "Измерьте длину стопы",
    ("Bir cetvel kullanarak topuğundan en uzun parmağının ucuna kadar olan çizimi ölç, bu senin ayak "
     "uzunluğundur."):
        "Линейкой измерьте контур от пятки до кончика самого длинного пальца: это длина вашей стопы.",
    "Eklem çevresini ölç": "Измерьте обхват стопы",
    ("Ayağının en geniş kısmının etrafına bir ölçüm bandı yerleştir, sıkı tut ama çok sıkı çekmen, bu senin ayak "
     "genişliğindir."):
        "Оберните сантиметровую ленту вокруг самой широкой части стопы, плотно, но не затягивая: это обхват "
        "вашей стопы.",
    "Ayakkabı numaranı belirlemek için beden kılavuzu ile alınan ölçüleri kullan.":
        "Подберите размер по таблице, используя полученные мерки.",
    "Lütfen çiplak ayakla ölç.": "Измеряйте босиком.",
    "Genellikle biri diğerinden daha büyük olabileceğinden her iki ayaği da ölçmeni öneririz.":
        "Измерьте обе стопы: часто одна немного больше другой.",
    "En uzun ayak parmağinin her zaman başparmağin olmayabileceğini lütfen unutma.":
        "Помните, что самым длинным пальцем не всегда бывает большой.",
    "Seçim yaparken lütfen büyük bedeni kullan.": "При выборе ориентируйтесь на мерки большей стопы.",
    "Bedenler arasinda kararsiz kaldiysan büyük bedeni tercih etmeni öneririz.":
        "Если сомневаетесь между двумя размерами, выберите больший.",
})

_SPACE = re.compile(r"\s+")
_INDEX = None


def _norm(s):
    return _SPACE.sub(" ", str(s or "")).strip().casefold()


def _index():
    global _INDEX
    if _INDEX is None:
        _INDEX = {_norm(k): v for k, v in TRANSLATIONS.items()}
    return _INDEX


SIZE_TOKEN = re.compile(r"(?<![A-Za-zÀ-ž])(?:\d*X{0,5}[SML]|XS|\d?XL|X{1,5}L|EUR|UK|EU|US|ONESIZE|[A-H]{1,2}"
                        r"|\d+(?:[.,]\d+)?[A-Z]?)(?![A-Za-zÀ-ž])")


def needs_translation(s):
    """False for a text that is only sizes / numbers / ranges (XS, 40–42, XS/L, 40L–42L, 29", EUR), True when
    any word is left. Pure."""
    rest = SIZE_TOKEN.sub("", str(s or ""))
    return bool(re.search(r"[A-Za-zÀ-žА-яЁё]{2,}", rest))


def translate(s):
    """Russian for a source text; raises Untranslated([s]) when there is none."""
    v = _index().get(_norm(s))
    if v is None:
        raise Untranslated([s])
    return v


def missing(texts):
    """The texts (that need one) without a translation, in order. Pure."""
    idx = _index()
    return [t for t in texts if needs_translation(t) and _norm(t) not in idx]
