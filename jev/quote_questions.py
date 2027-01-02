"""Why each quote field matters, what to ask the buyer, and which language to ask in.

All text here is fixed. It never contains anything from the buyer's message, so it is safe to keep
in the append-only classification history.
"""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from typing import Any, Dict, List, Mapping, Tuple

QUESTION_LANGUAGES: Tuple[str, ...] = ("en", "zh", "es", "pt", "fr", "de", "ru")

# Shown to the seller. Chinese when the inquiry is in Chinese, otherwise English.
WHY_IT_MATTERS: Dict[str, Dict[str, str]] = {
    "product": {
        "en": "Without a named product or part there is nothing to price.",
        "zh": "没有明确的产品或零件，就无法报价。",
    },
    "quantity": {
        "en": "Quantity sets the unit price, setup cost per part, and production time.",
        "zh": "数量决定单价、分摊到每件的准备费用和生产周期。",
    },
    "material": {
        "en": "The material grade sets raw material cost and the process.",
        "zh": "材料牌号决定原料成本和加工工艺。",
    },
    "drawing": {
        "en": "Shape and dimensions decide the process, working time, and price.",
        "zh": "外形和尺寸决定工艺、工时和价格。",
    },
    "tolerance": {
        "en": "Tighter tolerances need slower processes and more inspection.",
        "zh": "公差越严，加工越慢，检验越多，成本越高。",
    },
    "surface_finish": {
        "en": "Finishing adds process steps, cost, and lead time.",
        "zh": "表面处理会增加工序、成本和交期。",
    },
    "thickness": {
        "en": "Sheet thickness decides material use and the cutting and bending process.",
        "zh": "板厚决定用料以及切割、折弯工艺。",
    },
    "tooling": {
        "en": "A new mold is a separate cost and adds lead time.",
        "zh": "新开模具需要单独计费，并会增加交期。",
    },
    "annual_volume": {
        "en": "Yearly volume decides the mold life, number of cavities, and unit price.",
        "zh": "年用量决定模具寿命、穴数和单价。",
    },
    "specification": {
        "en": "The model or main parameters decide which machine fits and what it costs.",
        "zh": "型号或主要技术参数决定选型和价格。",
    },
    "part_number": {
        "en": "The part number identifies the exact part and avoids a wrong delivery.",
        "zh": "零件号能确定准确的配件，避免发错货。",
    },
    "machine_model": {
        "en": "Whether a part fits depends on the machine's brand, model, and serial number.",
        "zh": "配件是否适配取决于主机的品牌、型号和序列号。",
    },
    "power_supply": {
        "en": "Motors and controls must match the local voltage, frequency, and phases.",
        "zh": "电机和电控必须匹配当地的电压、频率和相数。",
    },
    "emission_standard": {
        "en": "The destination's emission rules decide which engine can be registered there.",
        "zh": "目的国的排放法规决定可以使用哪种发动机。",
    },
    "steering_side": {
        "en": "Left-hand or right-hand drive changes the cab and chassis.",
        "zh": "左舵或右舵决定驾驶室和底盘配置。",
    },
    "certification": {
        "en": "Required certificates add testing and documents, and may be needed for import.",
        "zh": "认证会增加检测和文件费用，也可能是进口的必要条件。",
    },
    "delivery_date": {
        "en": "The required date shows whether capacity is free or a rush charge applies.",
        "zh": "交货时间决定能否排产，以及是否需要加急费用。",
    },
    "destination": {
        "en": "The destination sets freight and packing, and which local rules apply.",
        "zh": "目的地决定运费和包装，以及适用哪些当地法规。",
    },
    "incoterm": {
        "en": "The trade term decides which costs the price includes.",
        "zh": "贸易术语决定报价包含哪些费用。",
    },
}

QUESTIONS: Dict[str, Dict[str, str]] = {
    "product": {
        "en": "Which product or part do you need a quote for?",
        "zh": "请问您需要哪种产品或零件的报价？",
        "es": "¿Para qué producto o pieza necesita la cotización?",
        "pt": "Para qual produto ou peça precisa da cotação?",
        "fr": "Pour quel produit ou quelle pièce souhaitez-vous un devis ?",
        "de": "Für welches Produkt oder Teil benötigen Sie ein Angebot?",
        "ru": "На какой товар или какую деталь вам нужно коммерческое предложение?",
    },
    "quantity": {
        "en": "What quantity do you need? If it may vary, please give two or three quantities to price.",
        "zh": "请问需要多少数量？如果数量未定，可以给两三个数量，我们分别报价。",
        "es": "¿Qué cantidad necesita? Si puede variar, indíquenos dos o tres cantidades para cotizar.",
        "pt": "Qual é a quantidade necessária? Se puder variar, indique duas ou três quantidades para cotarmos.",
        "fr": "Quelle quantité vous faut-il ? Si elle peut varier, indiquez-nous deux ou trois quantités à chiffrer.",
        "de": "Welche Stückzahl benötigen Sie? Falls sie noch offen ist, nennen Sie uns bitte zwei oder drei Mengen.",
        "ru": "Какое количество вам нужно? Если оно может меняться, укажите два-три варианта для расчёта.",
    },
    "material": {
        "en": "Which material and grade do you need, for example 6061-T6, 304 stainless steel, or PA66?",
        "zh": "请问需要什么材料和牌号，例如 6061-T6、304 不锈钢或 PA66？",
        "es": "¿Qué material y grado necesita, por ejemplo 6061-T6, acero inoxidable 304 o PA66?",
        "pt": "Qual material e qual grau são necessários, por exemplo 6061-T6, aço inoxidável 304 ou PA66?",
        "fr": "Quelle matière et quelle nuance vous faut-il, par exemple 6061-T6, inox 304 ou PA66 ?",
        "de": "Welchen Werkstoff und welche Güte benötigen Sie, zum Beispiel 6061-T6, Edelstahl 304 oder PA66?",
        "ru": "Какой материал и какая марка вам нужны, например 6061-T6, нержавеющая сталь 304 или PA66?",
    },
    "drawing": {
        "en": "Could you send the drawings or 3D files (PDF, STEP, or DWG), or the main dimensions?",
        "zh": "能否提供图纸或 3D 文件（PDF、STEP 或 DWG），或主要尺寸？",
        "es": "¿Podría enviarnos los planos o archivos 3D (PDF, STEP o DWG), o las medidas principales?",
        "pt": "Poderia enviar os desenhos ou arquivos 3D (PDF, STEP ou DWG), ou as dimensões principais?",
        "fr": "Pourriez-vous nous envoyer les plans ou les fichiers 3D (PDF, STEP ou DWG), ou les dimensions principales ?",
        "de": "Könnten Sie uns die Zeichnungen oder 3D-Dateien (PDF, STEP oder DWG) oder die Hauptmaße senden?",
        "ru": "Не могли бы вы прислать чертежи или 3D-файлы (PDF, STEP или DWG) либо основные размеры?",
    },
    "tolerance": {
        "en": "Which tolerances apply? If none are critical, can we use ISO 2768-m?",
        "zh": "请问公差要求是多少？如无特殊要求，能否按 ISO 2768-m 执行？",
        "es": "¿Qué tolerancias se aplican? Si ninguna es crítica, ¿podemos usar ISO 2768-m?",
        "pt": "Quais tolerâncias se aplicam? Se nenhuma for crítica, podemos usar a ISO 2768-m?",
        "fr": "Quelles tolérances s'appliquent ? Si aucune n'est critique, pouvons-nous appliquer l'ISO 2768-m ?",
        "de": "Welche Toleranzen gelten? Falls keine kritisch sind, dürfen wir ISO 2768-m verwenden?",
        "ru": "Какие допуски требуются? Если критичных нет, можно ли использовать ISO 2768-m?",
    },
    "surface_finish": {
        "en": "What surface finish, treatment, or color do you need?",
        "zh": "请问需要什么表面处理、表面要求或颜色？",
        "es": "¿Qué acabado superficial, tratamiento o color necesita?",
        "pt": "Qual acabamento superficial, tratamento ou cor é necessário?",
        "fr": "Quel état de surface, quel traitement ou quelle couleur souhaitez-vous ?",
        "de": "Welche Oberfläche, Behandlung oder Farbe benötigen Sie?",
        "ru": "Какая обработка поверхности, какое покрытие или какой цвет вам нужны?",
    },
    "thickness": {
        "en": "What sheet thickness do you need?",
        "zh": "请问板厚是多少？",
        "es": "¿Qué espesor de chapa necesita?",
        "pt": "Qual é a espessura da chapa?",
        "fr": "Quelle épaisseur de tôle vous faut-il ?",
        "de": "Welche Blechdicke benötigen Sie?",
        "ru": "Какая толщина листа вам нужна?",
    },
    "tooling": {
        "en": "Do you already have a mold, or should we quote a new one?",
        "zh": "请问您已有模具，还是需要我们报新开模具的费用？",
        "es": "¿Ya tiene un molde o debemos cotizar uno nuevo?",
        "pt": "Já possui um molde ou devemos cotar um novo?",
        "fr": "Avez-vous déjà un moule, ou devons-nous en chiffrer un nouveau ?",
        "de": "Haben Sie bereits eine Spritzgussform, oder sollen wir eine neue anbieten?",
        "ru": "У вас уже есть пресс-форма или нужно рассчитать изготовление новой?",
    },
    "annual_volume": {
        "en": "What yearly volume do you expect?",
        "zh": "请问预计年用量是多少？",
        "es": "¿Qué volumen anual prevé?",
        "pt": "Qual é o volume anual previsto?",
        "fr": "Quel volume annuel prévoyez-vous ?",
        "de": "Mit welcher Jahresmenge rechnen Sie?",
        "ru": "Какой годовой объём вы планируете?",
    },
    "specification": {
        "en": "Which model do you need, or what are the main technical parameters, such as capacity, size, and power?",
        "zh": "请问需要哪个型号？或请提供主要技术参数，例如产能、规格尺寸和功率。",
        "es": "¿Qué modelo necesita, o cuáles son los principales parámetros técnicos, como capacidad, tamaño y potencia?",
        "pt": "Qual modelo é necessário, ou quais são os principais parâmetros técnicos, como capacidade, tamanho e potência?",
        "fr": "Quel modèle vous faut-il, ou quels sont les principaux paramètres techniques, comme la capacité, les dimensions et la puissance ?",
        "de": "Welches Modell benötigen Sie, oder was sind die wichtigsten technischen Daten, zum Beispiel Kapazität, Größe und Leistung?",
        "ru": "Какая модель вам нужна или каковы основные технические параметры, например производительность, размеры и мощность?",
    },
    "part_number": {
        "en": "What is the part number? A photo of the part or its label also helps.",
        "zh": "请问零件号是多少？也可以提供配件或其铭牌的照片。",
        "es": "¿Cuál es el número de pieza? También ayuda una foto de la pieza o de su etiqueta.",
        "pt": "Qual é o número da peça? Uma foto da peça ou da etiqueta também ajuda.",
        "fr": "Quelle est la référence de la pièce ? Une photo de la pièce ou de son étiquette est aussi utile.",
        "de": "Wie lautet die Teilenummer? Ein Foto des Teils oder des Typenschilds hilft ebenfalls.",
        "ru": "Укажите, пожалуйста, номер детали. Также поможет фото детали или её маркировки.",
    },
    "machine_model": {
        "en": "Which machine is the part for (brand, model, and serial number)?",
        "zh": "请问配件用于哪台设备（品牌、型号和序列号）？",
        "es": "¿Para qué máquina es la pieza (marca, modelo y número de serie)?",
        "pt": "Para qual máquina é a peça (marca, modelo e número de série)?",
        "fr": "Pour quelle machine est cette pièce (marque, modèle et numéro de série) ?",
        "de": "Für welche Maschine ist das Teil (Marke, Modell und Seriennummer)?",
        "ru": "Для какой машины нужна деталь (марка, модель и серийный номер)?",
    },
    "power_supply": {
        "en": "What is your power supply (voltage, frequency, and phases)?",
        "zh": "请问当地电源是什么规格（电压、频率和相数）？",
        "es": "¿Qué alimentación eléctrica tiene (tensión, frecuencia y número de fases)?",
        "pt": "Qual é a alimentação elétrica no local (tensão, frequência e número de fases)?",
        "fr": "Quelle est votre alimentation électrique (tension, fréquence et nombre de phases) ?",
        "de": "Welche Stromversorgung haben Sie (Spannung, Frequenz und Phasen)?",
        "ru": "Какое у вас электропитание (напряжение, частота и число фаз)?",
    },
    "emission_standard": {
        "en": "Which engine emission standard applies in your country, for example Euro 5 or Tier 4?",
        "zh": "请问当地适用哪种发动机排放标准，例如欧五或 Tier 4？",
        "es": "¿Qué norma de emisiones del motor se aplica en su país, por ejemplo Euro 5 o Tier 4?",
        "pt": "Qual norma de emissões do motor se aplica no seu país, por exemplo Euro 5 ou Tier 4?",
        "fr": "Quelle norme d'émissions moteur s'applique dans votre pays, par exemple Euro 5 ou Tier 4 ?",
        "de": "Welche Abgasnorm gilt in Ihrem Land, zum Beispiel Euro 5 oder Tier 4?",
        "ru": "Какой экологический стандарт двигателя действует в вашей стране, например Euro 5 или Tier 4?",
    },
    "steering_side": {
        "en": "Do you need left-hand or right-hand drive?",
        "zh": "请问需要左舵还是右舵？",
        "es": "¿Necesita el volante a la izquierda o a la derecha?",
        "pt": "Precisa do volante à esquerda ou à direita?",
        "fr": "Vous faut-il le volant à gauche ou à droite ?",
        "de": "Benötigen Sie Links- oder Rechtslenkung?",
        "ru": "Вам нужен левый или правый руль?",
    },
    "certification": {
        "en": "Which certificates or standards do you need, for example CE?",
        "zh": "请问需要哪些认证或标准，例如 CE？",
        "es": "¿Qué certificados o normas necesita, por ejemplo CE?",
        "pt": "Quais certificados ou normas são necessários, por exemplo CE?",
        "fr": "Quels certificats ou quelles normes vous faut-il, par exemple CE ?",
        "de": "Welche Zertifikate oder Normen benötigen Sie, zum Beispiel CE?",
        "ru": "Какие сертификаты или стандарты вам нужны, например CE или EAC?",
    },
    "delivery_date": {
        "en": "When do you need delivery?",
        "zh": "请问希望什么时候交货？",
        "es": "¿Para cuándo necesita la entrega?",
        "pt": "Para quando precisa da entrega?",
        "fr": "Pour quand avez-vous besoin de la livraison ?",
        "de": "Wann benötigen Sie die Lieferung?",
        "ru": "К какому сроку вам нужна поставка?",
    },
    "destination": {
        "en": "Which city, port, and country should we ship to?",
        "zh": "请问货物运到哪个国家、城市或港口？",
        "es": "¿A qué ciudad, puerto y país debemos enviar la mercancía?",
        "pt": "Para qual cidade, porto e país devemos enviar?",
        "fr": "Vers quelle ville, quel port et quel pays devons-nous expédier ?",
        "de": "In welche Stadt, zu welchem Hafen und in welches Land sollen wir liefern?",
        "ru": "В какой город, порт и страну нужно отправить товар?",
    },
    "incoterm": {
        "en": "Which Incoterm should we quote, for example FOB or CIF?",
        "zh": "请问按哪种贸易术语报价，例如 FOB 或 CIF？",
        "es": "¿Qué Incoterm debemos cotizar, por ejemplo FOB o CIF?",
        "pt": "Qual Incoterm devemos cotar, por exemplo FOB ou CIF?",
        "fr": "Quel Incoterm devons-nous chiffrer, par exemple FOB ou CIF ?",
        "de": "Welchen Incoterm sollen wir anbieten, zum Beispiel FOB oder CIF?",
        "ru": "На каких условиях Инкотермс подготовить предложение, например FOB или CIF?",
    },
}

# For a parts list where only some rows give the value.
INCOMPLETE_ROWS_QUESTIONS: Dict[str, Dict[str, str]] = {
    "quantity": {
        "en": "Some lines in your parts list have no quantity. Could you complete them?",
        "zh": "零件清单中有几行没有数量，能否补充？",
        "es": "En algunas líneas de su lista de piezas falta la cantidad. ¿Podría completarlas?",
        "pt": "Em algumas linhas da sua lista de peças falta a quantidade. Poderia completá-las?",
        "fr": "La quantité manque sur certaines lignes de votre liste de pièces. Pourriez-vous les compléter ?",
        "de": "In einigen Zeilen Ihrer Stückliste fehlt die Menge. Könnten Sie diese ergänzen?",
        "ru": "В некоторых строках вашего списка деталей не указано количество. Не могли бы вы их дополнить?",
    },
    "material": {
        "en": "Some lines in your parts list have no material. Could you complete them?",
        "zh": "零件清单中有几行没有材料，能否补充？",
        "es": "En algunas líneas de su lista de piezas falta el material. ¿Podría completarlas?",
        "pt": "Em algumas linhas da sua lista de peças falta o material. Poderia completá-las?",
        "fr": "La matière manque sur certaines lignes de votre liste de pièces. Pourriez-vous les compléter ?",
        "de": "In einigen Zeilen Ihrer Stückliste fehlt der Werkstoff. Könnten Sie diese ergänzen?",
        "ru": "В некоторых строках вашего списка деталей не указан материал. Не могли бы вы их дополнить?",
    },
}


def why_it_matters(field: str, language: str) -> str:
    return WHY_IT_MATTERS[field]["zh" if language == "zh" else "en"]


def suggested_question(field: str, language: str, *, incomplete_rows: bool = False) -> str:
    table = INCOMPLETE_ROWS_QUESTIONS if incomplete_rows else QUESTIONS
    return table[field][language]


# ---------------------------------------------------------------------------
# Text of the thread
# ---------------------------------------------------------------------------

_QUOTED_REPLY_RE = re.compile(
    r"^\s*(?:>.*|-{2,}\s*(?:original message|forwarded message|原始邮件|转发邮件|mensaje original|mensagem original"
    r"|message d'origine|urspr[üu]ngliche nachricht|исходное сообщение).*"
    r"|(?:on|el|em|le|am)\s.{5,120}\s(?:wrote|escribi[óo]|escreveu|a écrit|schrieb.{0,60}):\s*"
    r"|(?:from|发件人|de|von|от)\s?[:：].{3,200})$",
    re.IGNORECASE | re.MULTILINE,
)


def newest_message(body: str) -> str:
    """The body without the quoted thread below it. The whole body if nothing is above the quote."""
    m = _QUOTED_REPLY_RE.search(body)
    newest = body[:m.start()] if m else body
    return newest if newest.strip() else body


@lru_cache(maxsize=1)
def _own_question_patterns() -> List[Tuple[str, "re.Pattern[str]"]]:
    """Each suggested question, allowing for line breaks and quote marks inside it."""
    patterns = []
    for table in (QUESTIONS, INCOMPLETE_ROWS_QUESTIONS):
        for texts in table.values():
            for text in texts.values():
                words = [re.escape(w) for w in text.split()]
                patterns.append((text.split()[0][:12].lower(), re.compile(r"[\s>|*]+".join(words), re.IGNORECASE)))
    return patterns


def without_own_questions(text: str) -> str:
    """Drop suggested questions quoted back in a reply, so "for example 6061-T6" is not an answer."""
    lowered = text.lower()
    for first_word, pattern in _own_question_patterns():
        if first_word in lowered:
            text = pattern.sub(" ", text)
    return text


# ---------------------------------------------------------------------------
# Language detection
# ---------------------------------------------------------------------------


def _plain(text: str) -> str:
    """Lower case without accents, so "cotizacion" and "cotización" are the same word."""
    decomposed = unicodedata.normalize("NFKD", text.lower())
    return "".join(c for c in decomposed if not unicodedata.combining(c))


# Frequent words of business email. Languages without question texts are listed so that their text is
# not taken for a neighbor: Italian for Spanish, Dutch for German.
_FREQUENT_WORDS: Dict[str, str] = {
    "en": "the and for of to is are we you your our with please need have would can could from this that quote quotation "
          "price pieces regards dear hello hi thank thanks if it be will as per at in on by looking send us attached "
          "delivery drawing quantity",
    "es": "el la los las de del al para por con una un que necesitamos necesito nos nuestro nuestra su sus precio cotizacion "
          "cotizar piezas unidades saludos estimados estimado gracias segun enviar cantidad hola buenos buenas dias y o en "
          "favor somos estamos plano adjunto entrega es empresa solicitar",
    "pt": "o a os as de do da dos das ao para por com uma um que precisamos preciso nos nosso nossa seu sua preco cotacao "
          "cotar orcamento pecas unidades prezados prezado obrigado obrigada conforme enviar quantidade ola bom dia e ou em "
          "no na favor somos estamos nao desenho anexo entrega empresa gostaria solicitar",
    "fr": "le la les de du des pour par avec une un que nous vous votre vos notre nos avons besoin prix devis pieces merci "
          "bonjour cordialement selon quantite et ou en est sont dans au aux sur plan joint livraison souhaitons pourriez "
          "demande ci",
    "de": "der die das den dem des und fur fuer mit von wir sie ihr ihre ihren unser unsere uns benotigen benoetigen brauchen "
          "preis angebot stuck stueck bitte danke gruße grußen gruesse guten tag sehr geehrte nach ein eine einen ist sind "
          "auf im zu zum bei zeichnung lieferung anbei aus oder",
    "it": "il lo la i gli le di del della dei per con una un che abbiamo bisogno vostro vostra nostro nostra prezzo "
          "preventivo pezzi grazie buongiorno cordiali saluti secondo quantita e o in siamo sono disegno allegato consegna "
          "vorremmo richiesta",
    "nl": "de het een en van voor met wij we u uw ons onze nodig prijs offerte stuks graag bedankt geachte zijn is op te "
          "naar tekening bijlage levering kunt",
    "pl": "i w na do z ze dla prosimy prosze o oferte cena cene sztuk potrzebujemy dzien dobry oraz jest sa rysunek "
          "zalaczeniu dostawa pozdrawiam",
    "tr": "ve icin bir bu ile fiyat teklif adet lutfen merhaba tesekkurler istiyoruz ihtiyacimiz cizim ekte teslimat var",
    "id": "dan untuk yang dengan kami anda harga penawaran mohon terima kasih buah di dari ini gambar terlampir pengiriman",
    "vi": "va cho cua chung toi ban gia bao can cam on xin chao kinh gui chiec cai ban ve giao hang",
    "ro": "si pentru cu de la va rugam pret oferta bucati avem nevoie multumesc buna ziua este sunt desen atasat livrare",
}


@lru_cache(maxsize=1)
def _word_weights() -> Dict[str, Dict[str, float]]:
    """word -> {language: weight}. A word shared by several languages counts less for each."""
    languages: Dict[str, List[str]] = {}
    for language, words in _FREQUENT_WORDS.items():
        for word in set(words.split()):
            languages.setdefault(word, []).append(language)
    return {word: {lang: 1.0 / len(langs) for lang in langs} for word, langs in languages.items()}


_UKRAINIAN_RE = re.compile(r"[іїєґІЇЄҐ]")
_OTHER_CYRILLIC_RE = re.compile(r"[ўЎјљњћђџЈЉЊЋЂЏѓќЃЌәғқңөұүһӘҒҚҢӨҰҮҺ]")


def detect_language(text: str) -> str:
    """ISO 639-1 code of business email text, or "und" when it cannot be told."""
    cjk = len(re.findall(r"[\u4e00-\u9fff]", text))
    kana = len(re.findall(r"[\u3040-\u30ff]", text))
    hangul = len(re.findall(r"[\uac00-\ud7af]", text))
    cyrillic = len(re.findall(r"[\u0400-\u04ff]", text))
    latin_words = re.findall(r"[^\W\d_]{2,}", re.sub(r"[\u0400-\u04ff\u3040-\u30ff\u4e00-\u9fff\uac00-\ud7af]", " ", text))
    other = len(re.findall(r"[\u0370-\u03ff\u0590-\u06ff\u0750-\u077f\u0900-\u0dff\u0e00-\u0e7f]", text))
    if kana >= 3 and kana * 10 >= cjk:
        return "ja"
    if hangul >= 3 and hangul >= len(latin_words):
        return "ko"
    # Chinese text about parts is full of Latin codes, and an English email may end with a Chinese address.
    if cjk >= 2 and cjk * 2 >= len(latin_words):
        return "zh"
    if cyrillic >= 3 and cyrillic >= len(latin_words):
        if _UKRAINIAN_RE.search(text):
            return "uk"
        if _OTHER_CYRILLIC_RE.search(text) or (cyrillic >= 60 and not re.search(r"[ыэёЫЭЁ]", text)):
            return "und"  # Kazakh, Serbian, Bulgarian, ...
        return "ru"
    if other >= 3 and other >= len(latin_words):
        return "und"
    return _latin_language(text)


def _latin_language(text: str) -> str:
    words = re.findall(r"[^\W\d_]+", _plain(text))
    weights = _word_weights()
    scores: Dict[str, float] = {}
    for word in words:
        for language, weight in weights.get(word, {}).items():
            scores[language] = scores.get(language, 0.0) + weight
    if not scores:
        return "und"
    ranked = sorted(scores.items(), key=lambda item: (-item[1], item[0] != "en", item[0]))
    best, score = ranked[0]
    second = ranked[1][1] if len(ranked) > 1 else 0.0
    if score < 1.0 or score < 0.06 * len(words) or score - second < 0.25:
        return "und"
    return best


def buyer_language(payload: Mapping[str, Any], subject: str, body: str) -> Tuple[str, bool]:
    """(language to ask in, whether the field rules can read the buyer's language).

    A ``language`` given with the inquiry wins. English is the fallback.
    """
    given = payload.get("language")
    if isinstance(given, str) and re.match(r"^[A-Za-z]{2,3}(?:[-_].*)?$", given.strip()):
        code = given.strip()[:2].lower()
        return (code, True) if code in QUESTION_LANGUAGES else ("en", False)
    for text in (newest_message(body), f"{subject}\n{body}", subject):
        code = detect_language(text[:5000])
        if code != "und":
            return (code, True) if code in QUESTION_LANGUAGES else ("en", False)
    # Too short to tell ("500 pcs 6061"). Another script or an unknown Latin language is not readable.
    letters = re.findall(r"[^\W\d_]", f"{subject} {body}")
    readable = len(letters) < 40 or sum(c.isascii() for c in letters) >= 0.9 * len(letters)
    return "en", readable
