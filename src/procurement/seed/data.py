"""Fictional demonstration data. Every company, product and price here is invented.

Supplier URLs use the reserved ``.example`` TLD so nothing points at a real site.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal as D

from procurement.services.administration.catalogue import PERMISSIONS as CATALOGUE_PERMISSIONS

ORG_NAME = "Northwind Industrial Supply (DEMO)"
ORG_SLUG = "demo-northwind"

# The catalogue lives in services/administration/catalogue.py; the demo roles below are the older
# demo-specific bundles and deliberately carry NO administration permissions (the demo
# administrator uses the predefined Organization Admin role).
PERMISSIONS = {
    code: desc
    for code, desc in CATALOGUE_PERMISSIONS.items()
    if not code.startswith("organization.members") and code != "organization.roles.assign"
}
_WORKFLOW = [
    "comparison.read",
    "comparison.manage",
    "approval.submit",
    "quote.read",
    "quote.manage",
]
ROLES = {
    "category_manager": list(PERMISSIONS),
    "buyer": [
        "catalog.read",
        "catalog.import",
        "search.run",
        "inquiry.read",
        "inquiry.manage",
        "customer.read",
        "customer.manage",
        "customer_quote.read",
        "customer_quote.manage",
        *_WORKFLOW,
    ],
    "viewer": [
        "catalog.read",
        "inquiry.read",
        "comparison.read",
        "quote.read",
        "customer.read",
        "customer_quote.read",
    ],
}
ADMIN_USER = ("admin@demo.example", "Alex Admin (Organization Admin)")
USERS = [  # email, display name, role
    ("maria.keller@demo.example", "Maria Keller (Category Manager)", "category_manager"),
    ("omar.haddad@demo.example", "Omar Haddad (Buyer)", "buyer"),
    ("lena.novak@demo.example", "Lena Novak (Viewer)", "viewer"),
]


@dataclass(frozen=True)
class P:
    code: str
    name: str
    manufacturer: str
    model: str
    category: str
    uom: str
    description: str


PRODUCTS = [
    P(
        "FX-HB-M10-50",
        "Hex bolt M10x50 A2 stainless",
        "Brandt Fasteners",
        "HB-M10-50",
        "Fasteners",
        "pcs",
        "DIN 933 hex head bolt, A2-70 stainless",
    ),
    P(
        "FX-HN-M10",
        "Hex nut M10 A2 stainless",
        "Brandt Fasteners",
        "HN-M10",
        "Fasteners",
        "pcs",
        "DIN 934 hex nut, A2-70 stainless",
    ),
    P(
        "FX-WS-M10",
        "Washer M10 zinc plated",
        "Brandt Fasteners",
        "WS-M10",
        "Fasteners",
        "pcs",
        "DIN 125 flat washer",
    ),
    P(
        "EL-CB-3C15",
        "Control cable 3x1.5 mm2 (100 m)",
        "Voltaris Cable",
        "CB-3C15-100",
        "Electrical",
        "roll",
        "PVC sheathed multicore control cable",
    ),
    P(
        "EL-CT-24V",
        "Contactor 24 V coil 25 A",
        "Voltaris Controls",
        "CT-25-24",
        "Electrical",
        "pcs",
        "3-pole contactor, DIN-rail mount",
    ),
    P(
        "EL-PS-24V10",
        "Power supply 24 V DC 10 A",
        "Voltaris Controls",
        "PS-2410",
        "Electrical",
        "pcs",
        "Switch-mode DIN-rail power supply",
    ),
    P(
        "SF-GL-NIT-L",
        "Nitrile safety gloves size L (box 100)",
        "Halden Safety",
        "GL-NIT-L",
        "Safety",
        "box",
        "Disposable powder-free nitrile gloves",
    ),
    P(
        "SF-HM-WH",
        "Safety helmet white",
        "Halden Safety",
        "HM-W200",
        "Safety",
        "pcs",
        "EN 397 industrial safety helmet",
    ),
    P(
        "SF-GG-CL",
        "Safety goggles clear",
        "Halden Safety",
        "GG-C10",
        "Safety",
        "pcs",
        "EN 166 anti-fog goggles",
    ),
    P(
        "PK-ST-48",
        "Stretch film 500 mm x 300 m",
        "Corvin Packaging",
        "ST-500-300",
        "Packaging",
        "roll",
        "23 micron hand stretch film",
    ),
    P(
        "PK-BX-40",
        "Corrugated carton 400x300x300",
        "Corvin Packaging",
        "BX-403030",
        "Packaging",
        "pcs",
        "Double-wall carton, flat-packed",
    ),
    P(
        "HY-HS-12",
        "Hydraulic hose 1/2 in, 2 m",
        "Tessler Hydraulics",
        "HS-12-2000",
        "Hydraulics",
        "pcs",
        "2SN hose with crimped fittings",
    ),
    P(
        "HY-FL-10",
        "Hydraulic oil filter element 10 micron",
        "Tessler Hydraulics",
        "FL-10M",
        "Hydraulics",
        "pcs",
        "Spin-on return line filter",
    ),
    P(
        "TL-DR-13",
        "Cordless drill driver 18 V",
        "Ardent Tools",
        "DR-18-13",
        "Tools",
        "pcs",
        "Brushless, two 4 Ah batteries",
    ),
]


@dataclass(frozen=True)
class S:
    key: str
    name: str
    country: str
    status: str  # SupplierStatus value
    domain: str
    # What the buyer recorded about this supplier. Demo values, like everything else here: the two
    # approved European distributors are the vetted ones, the rest are not (yet) trusted.
    trusted: bool = False
    credit_rating: str | None = None
    payment_terms: str | None = None
    incoterms: str | None = None


SUPPLIERS = [
    S(
        "brandt",
        "Brandt Fasteners GmbH",
        "DE",
        "approved",
        "brandt-fasteners.example",
        trusted=True,
        credit_rating="A+",
        payment_terms="Net 30",
        incoterms="FOB",
    ),
    S(
        "voltaris",
        "Voltaris Electric Distribution",
        "NL",
        "approved",
        "voltaris-dist.example",
        trusted=True,
        credit_rating="A",
        payment_terms="Net 45",
        incoterms="CIF",
    ),
    S(
        "halden",
        "Halden Safety Supply Ltd",
        "GB",
        "approved",
        "halden-safety.example",
        trusted=True,
        credit_rating="A",
        payment_terms="Net 30",
        incoterms="FOB",
    ),
    S(
        "corvin",
        "Corvin Packaging Solutions",
        "PL",
        "approved",
        "corvin-pack.example",
        credit_rating="B",
        payment_terms="Net 14",
        incoterms="EXW",
    ),
    S(
        "tessler",
        "Tessler Hydraulics Inc.",
        "US",
        "pending_review",
        "tessler-hyd.example",
        credit_rating="B",
        payment_terms="Net 60",
        incoterms="FOB",
    ),
    S("ardent", "Ardent Tools & Equipment", "US", "candidate", "ardent-tools.example"),
    S(
        "sunrise",
        "Sunrise Industrial Trading",
        "CN",
        "candidate",
        "sunrise-trading.example",
        credit_rating="C",
        payment_terms="Prepayment",
        incoterms="EXW",
    ),
]

# (product code, supplier key, price, currency, qty, moq, lead_days, quoted_on)
QUOTES = [
    ("FX-HB-M10-50", "brandt", D("0.2900"), "EUR", D("1000"), D("500"), 7, date(2026, 8, 12)),
    ("FX-HB-M10-50", "sunrise", D("0.1800"), "USD", D("5000"), D("2000"), 35, date(2026, 7, 2)),
    ("FX-HB-M10-50", "tessler", D("0.3400"), "USD", D("1000"), D("1000"), 14, date(2026, 6, 20)),
    ("FX-HN-M10", "brandt", D("0.1100"), "EUR", D("1000"), D("500"), 7, date(2026, 8, 12)),
    ("FX-HN-M10", "sunrise", D("0.0700"), "USD", D("5000"), D("2000"), 35, date(2026, 7, 2)),
    ("FX-WS-M10", "brandt", D("0.0300"), "EUR", D("2000"), D("1000"), 7, date(2026, 8, 12)),
    ("EL-CB-3C15", "voltaris", D("96.5000"), "EUR", D("10"), D("5"), 10, date(2026, 9, 1)),
    ("EL-CB-3C15", "sunrise", D("81.0000"), "USD", D("20"), D("20"), 42, date(2026, 7, 15)),
    ("EL-CT-24V", "voltaris", D("38.2000"), "EUR", D("20"), D("1"), 5, date(2026, 9, 1)),
    ("EL-CT-24V", "ardent", D("45.9000"), "USD", D("20"), D("5"), 12, date(2026, 8, 3)),
    ("EL-PS-24V10", "voltaris", D("72.4000"), "EUR", D("10"), D("1"), 5, date(2026, 9, 1)),
    ("EL-PS-24V10", "sunrise", D("49.9000"), "USD", D("50"), D("25"), 38, date(2026, 7, 15)),
    ("SF-GL-NIT-L", "halden", D("7.9500"), "GBP", D("100"), D("10"), 3, date(2026, 9, 10)),
    ("SF-GL-NIT-L", "sunrise", D("5.2000"), "USD", D("500"), D("200"), 30, date(2026, 7, 2)),
    ("SF-GL-NIT-L", "ardent", D("9.8000"), "USD", D("100"), D("10"), 6, date(2026, 8, 3)),
    ("SF-HM-WH", "halden", D("11.4000"), "GBP", D("50"), D("10"), 4, date(2026, 9, 10)),
    ("SF-GG-CL", "halden", D("4.1000"), "GBP", D("100"), D("20"), 4, date(2026, 9, 10)),
    ("SF-GG-CL", "ardent", D("5.6000"), "USD", D("100"), D("20"), 6, date(2026, 8, 3)),
    ("PK-ST-48", "corvin", D("6.7000"), "EUR", D("200"), D("50"), 6, date(2026, 8, 25)),
    ("PK-ST-48", "sunrise", D("5.1000"), "USD", D("1000"), D("500"), 33, date(2026, 7, 2)),
    ("PK-BX-40", "corvin", D("0.9800"), "EUR", D("1000"), D("500"), 6, date(2026, 8, 25)),
    ("HY-HS-12", "tessler", D("34.5000"), "USD", D("20"), D("5"), 9, date(2026, 6, 20)),
    ("HY-HS-12", "brandt", D("31.2000"), "EUR", D("20"), D("10"), 15, date(2026, 8, 12)),
    ("HY-FL-10", "tessler", D("18.9000"), "USD", D("40"), D("10"), 9, date(2026, 6, 20)),
    ("TL-DR-13", "ardent", D("129.0000"), "USD", D("5"), D("1"), 8, date(2026, 8, 3)),
    ("TL-DR-13", "voltaris", D("139.0000"), "EUR", D("5"), D("1"), 6, date(2026, 9, 1)),
    ("PK-ST-48", "brandt", D("7.4000"), "EUR", D("200"), D("100"), 9, date(2026, 8, 12)),
    ("EL-CT-24V", "brandt", D("41.5000"), "EUR", D("20"), D("10"), 8, date(2026, 8, 12)),
    ("TL-DR-13", "tessler", D("134.0000"), "USD", D("5"), D("1"), 10, date(2026, 6, 20)),
]


@dataclass(frozen=True)
class Inq:
    ref: str
    title: str
    status: str  # InquiryStatus
    review: str  # InquiryReviewStatus
    lines: list[tuple[str, str]]  # (product code, quantity)
    decision: str | None = None  # ReviewDecision, for completed examples
    rationale: str | None = None


INQUIRIES = [
    Inq(
        "REQ-2026-0101",
        "Workshop fasteners restock",
        "imported",
        "not_ready",
        [("FX-HB-M10-50", "20000"), ("FX-HN-M10", "20000")],
    ),
    Inq(
        "REQ-2026-0102",
        "Site safety consumables Q4",
        "open",
        "pending_review",
        [("SF-GL-NIT-L", "400"), ("SF-GG-CL", "150"), ("SF-HM-WH", "60")],
    ),
    Inq(
        "REQ-2026-0103",
        "Control panel refit",
        "open",
        "pending_review",
        [("EL-CT-24V", "40"), ("EL-PS-24V10", "12"), ("EL-CB-3C15", "30")],
    ),
    Inq(
        "REQ-2026-0104",
        "Press line hydraulics spares",
        "open",
        "clarification_requested",
        [("HY-HS-12", "25"), ("HY-FL-10", "40")],
    ),
    Inq(
        "REQ-2026-0098",
        "Warehouse packaging Q3",
        "closed",
        "approved",
        [("PK-ST-48", "300"), ("PK-BX-40", "2000")],
        "approved",
        "Corvin lead time and price within budget; EU supplier already approved.",
    ),
    Inq(
        "REQ-2026-0095",
        "Cordless tool pool",
        "closed",
        "rejected",
        [("TL-DR-13", "8")],
        "rejected",
        "Supplier is not yet approved and quote validity could not be confirmed.",
    ),
]

# Clearly labeled sample external-search observations: (query, supplier key, path, price, cur, moq, lead)
SAMPLE_SEARCH = [
    ("hex bolt m10x50 a2", "brandt", "p/hb-m10-50", D("0.3100"), "EUR", D("500"), 7),
    ("hex bolt m10x50 a2", "sunrise", "listing/m10x50-a2", D("0.1900"), "USD", D("2000"), 35),
]


@dataclass(frozen=True)
class Cust:
    key: str
    name: str
    contact_name: str
    email: str
    phone: str
    country_code: str
    currency: str
    notes: str


# ``aras`` is deliberately Persian: it proves the RTL path (shaping, bidi, font) end to end.
CUSTOMERS = [
    Cust(
        "aras",
        "شرکت صنایع آرس",
        "رضا احمدی",
        "reza.ahmadi@aras.example",
        "+98 21 5555 0101",
        "IR",
        "EUR",
        "Persian-language customer; quotations are issued in Persian. (DEMO)",
    ),
    Cust(
        "northgate",
        "Northgate Facilities Ltd",
        "James Whitfield",
        "james.whitfield@northgate.example",
        "+44 20 5555 0188",
        "GB",
        "GBP",
        "Facilities maintenance contractor; annual shutdown orders. (DEMO)",
    ),
    Cust(
        "delta",
        "Delta Food Processing",
        "Marta Nowak",
        "marta.nowak@delta-food.example",
        "+48 22 555 0142",
        "PL",
        "EUR",
        "Food-processing plant; seasonal spares. (DEMO)",
    ),
]


@dataclass(frozen=True)
class Sale:
    ref: str
    customer: str  # Cust.key
    title: str
    description: str
    status: str  # SalesRequestStatus
    origin: str  # SalesRequestOrigin
    currency: str
    days_ago: int


SALES_REQUESTS = [
    Sale(
        "SR-2026-0201",
        "northgate",
        "Pump overhaul kits",
        "Annual shutdown: seal kits and filter elements for the boiler feed pumps. (DEMO)",
        "open",
        "email",
        "GBP",
        12,
    ),
    Sale(
        "SR-2026-0202",
        "delta",
        "Conveyor line spares",
        "Belt and roller replacement for line 3 after the summer peak. (DEMO)",
        "draft",
        "manual",
        "EUR",
        3,
    ),
    Sale(
        "SR-2026-0203",
        "aras",
        "قطعات یدکی خط تولید",
        "درخواست مشتری برای کیت‌های آب‌بندی و المنت فیلتر خط تولید. (DEMO)",
        "sent",
        "manual",
        "EUR",
        7,
    ),
]


@dataclass(frozen=True)
class CustQuote:
    ref: str
    request: str  # Sale.ref
    status: str  # CustomerQuoteStatus
    currency: str
    days_ago: int  # when it was quoted
    valid_in_days: int  # validity date relative to the seeding day
    lines: list[tuple[str, str, str, str]]  # description, quantity, unit, unit_price
    terms: str | None = None
    notes: str | None = None


CUSTOMER_QUOTES = [
    CustQuote(
        "CQ-2026-0301",
        "SR-2026-0201",
        "ready",
        "GBP",
        10,
        21,
        [
            ("Hydraulic seal kit HS-12 (OEM)", "6", "set", "412.5000"),
            ("Filter element FL-10", "12", "pcs", "38.9000"),
        ],
        terms="Payment 30 days net. Delivery ex works, 10 working days.",
        notes="Prices held for the shutdown window. (DEMO)",
    ),
    CustQuote(
        "CQ-2026-0302",
        "SR-2026-0202",
        "draft",
        "EUR",
        2,
        30,
        [
            ("Conveyor belt 800 mm, 3-ply", "40", "m", "27.4000"),
            ("Roller 50 mm, galvanised", "60", "pcs", "9.1500"),
        ],
        terms="Offer valid 30 days. Transport not included.",
    ),
    CustQuote(
        "CQ-2026-0303",
        "SR-2026-0203",
        "sent",
        "EUR",
        6,
        24,
        [
            ("کیت آب‌بندی هیدرولیک HS-12", "6", "ست", "385.0000"),
            ("المنت فیلتر FL-10", "12", "عدد", "36.5000"),
        ],
        terms="پرداخت ۳۰ روز پس از تحویل. حمل و نقل به عهده خریدار است.",
        notes="قیمت‌ها بر اساس نرخ ارز روز صدور پیشنهاد است. (DEMO)",
    ),
]
