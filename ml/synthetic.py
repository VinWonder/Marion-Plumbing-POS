"""Synthetic bootstrap dataset for development.

Populates every table the ML pipeline reads with internally consistent history so the
feature engineering and model training stages can run end-to-end before real traffic exists.
Signals are deliberately embedded so the models have something real to learn:

* Fundi Bundler   - orders are composed from job "bundles" (e.g. instant shower + silicone + Tangit).
* Pricing         - realised price responds to branch stock scarcity, seasonal demand, fuel and bulk qty.
* Delivery cost   - depends on distance, road access, vehicle class, weight and the diesel index.
* Fraud           - new accounts, mule phones, shared devices, IP/geo mismatch, night-time, high value.
* Lead priority   - service type, urgency language, budget, attachments and customer type.
* Segments        - products differ in browse appeal, bulkiness, seasonality and defect rates.

Coordinates are approximate town centroids; fuel prices are a synthetic series. Everything written
here is development data and is safe to discard by re-running `python -m ml init-db`.
"""
from __future__ import annotations

import json
import math
import uuid
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from typing import Any

import numpy as np

from .db import connect, copy_rows
from .rules import estimate_road_km, haversine_km, round_shelf_price, vehicle_class

EAT = timezone(timedelta(hours=3))

# (county_id, name, lat, lng, is_urban, road_access_idx)
SUB_COUNTIES: list[tuple[int, str, float, float, bool, float]] = [
    (47, "Starehe", -1.2833, 36.8283, True, 1.00), (47, "Westlands", -1.2676, 36.8108, True, 1.00),
    (47, "Dagoretti North", -1.2900, 36.7600, True, 1.05), (47, "Lang'ata", -1.3600, 36.7500, True, 1.05),
    (47, "Kasarani", -1.2200, 36.9000, True, 1.10), (47, "Embakasi East", -1.3200, 36.9100, True, 1.10),
    (47, "Makadara", -1.3000, 36.8700, True, 1.00), (47, "Roysambu", -1.2180, 36.8890, True, 1.05),
    (47, "Kibra", -1.3130, 36.7880, True, 1.15), (22, "Ruiru", -1.1460, 36.9600, True, 1.10),
    (22, "Thika Town", -1.0333, 37.0693, True, 1.05), (22, "Kiambu", -1.1714, 36.8356, True, 1.10),
    (22, "Kikuyu", -1.2460, 36.6630, True, 1.15), (22, "Limuru", -1.1100, 36.6420, False, 1.20),
    (16, "Machakos Town", -1.5177, 37.2634, True, 1.15), (16, "Mavoko", -1.4560, 36.9780, True, 1.10),
    (34, "Kajiado North", -1.3960, 36.7440, True, 1.10), (34, "Kajiado East", -1.4730, 36.9600, True, 1.15),
    (32, "Nakuru Town East", -0.2833, 36.0667, True, 1.05), (32, "Naivasha", -0.7167, 36.4333, False, 1.20),
    (1, "Mvita", -4.0600, 39.6650, True, 1.00), (1, "Nyali", -4.0230, 39.7090, True, 1.05),
    (1, "Likoni", -4.0900, 39.6600, True, 1.20), (42, "Kisumu Central", -0.0917, 34.7680, True, 1.05),
    (27, "Kapseret", 0.5143, 35.2698, True, 1.10), (19, "Nyeri Central", -0.4201, 36.9476, True, 1.10),
    (21, "Kiharu", -0.7210, 37.1520, False, 1.25), (12, "Imenti North", 0.0470, 37.6490, False, 1.25),
    (3, "Kilifi North", -3.6300, 39.8500, False, 1.30), (37, "Lurambi", 0.2827, 34.7519, False, 1.30),
    (7, "Garissa Township", -0.4536, 39.6401, False, 1.60), (23, "Turkana Central", 3.1190, 35.5970, False, 1.90),
]
SUB_COUNTY_DEMAND = [9, 7, 5, 4, 6, 6, 5, 4, 3, 5, 4, 3, 3, 2, 2, 3, 3, 3, 3, 2, 3, 2, 1.5, 2, 2, 1.5, 1, 1, 1, 1, 0.4, 0.3]

# (code, name, sub_county, street, lat, lng, whatsapp)
BRANCHES = [
    ("NYM", "Nyamakima - Charles Rubia Branch", "Starehe", "Charles Rubia Rd, Nyamakima, Nairobi CBD",
     -1.2833, 36.8283, "+254700100200"),
    ("IND", "Industrial Area Branch", "Makadara", "Lunga Lunga Rd, Industrial Area, Nairobi",
     -1.3080, 36.8510, "+254700100201"),
    ("MSA", "Mombasa - Mwembe Tayari Branch", "Mvita", "Jomo Kenyatta Ave, Mwembe Tayari, Mombasa",
     -4.0560, 39.6670, "+254700100202"),
    ("KSM", "Kisumu - Oginga Odinga St Branch", "Kisumu Central", "Oginga Odinga St, Kisumu",
     -0.1020, 34.7540, "+254700100203"),
]

BRANDS = ["Vado", "Lorenzetti", "Tangit", "Kenpipe", "Pegler", "Twyford", "Pedrollo", "Roto", "Marion Pro", "Sika"]

CATEGORIES = [  # (slug, name, parent_slug)
    ("pipes-fittings", "Pipes & Fittings", None), ("ppr", "PPR Pipes & Fittings", "pipes-fittings"),
    ("pvc", "PVC Pipes & Fittings", "pipes-fittings"), ("gi", "GI Fittings", "pipes-fittings"),
    ("valves", "Valves & Stop Cocks", None), ("water-heating", "Water Heating", None),
    ("sanitaryware", "Sanitaryware", None), ("taps-mixers", "Taps & Mixers", None),
    ("adhesives-sealants", "Adhesives & Sealants", None), ("connectors", "Connectors & Hoses", None),
    ("tanks-pumps", "Tanks & Pumps", None), ("drainage", "Drainage & Traps", None), ("tools", "Fundi Tools", None),
]


@dataclass(frozen=True)
class ProductSpec:
    sku: str
    name: str
    brand: str
    category: str
    size: str | None
    weight_kg: float
    volume_cm3: float
    price: float
    qty_class: str          # pipe | fitting | consumable | unit | bulky
    appeal: float           # browse appeal: views per purchase multiplier
    defect_rate: float
    peak_months: tuple[int, ...] = ()


PRODUCTS: list[ProductSpec] = [
    ProductSpec("PPR-P20", "PPR Pipe PN20 20mm x 4m", "Kenpipe", "ppr", "20mm", 1.2, 6000, 650, "pipe", 2.0, 0.004),
    ProductSpec("PPR-P25", "PPR Pipe PN20 25mm x 4m", "Kenpipe", "ppr", "25mm", 1.8, 9000, 950, "pipe", 2.0, 0.004),
    ProductSpec("PPR-E20", "PPR Elbow 90 deg 20mm", "Marion Pro", "ppr", "20mm", 0.02, 40, 35, "fitting", 1.0, 0.006),
    ProductSpec("PPR-T20", "PPR Tee 20mm", "Marion Pro", "ppr", "20mm", 0.03, 50, 45, "fitting", 1.0, 0.006),
    ProductSpec("PPR-S20", "PPR Socket 20mm", "Marion Pro", "ppr", "20mm", 0.015, 30, 25, "fitting", 0.8, 0.005),
    ProductSpec("PPR-V20", "PPR Stop Valve 20mm", "Marion Pro", "ppr", "20mm", 0.15, 200, 750, "unit", 2.5, 0.02),
    ProductSpec("PPR-FA20", "PPR Female Adaptor 20mm x 1/2\"", "Marion Pro", "ppr", "20mm x 1/2\"", 0.06, 60, 180, "fitting", 1.2, 0.008),
    ProductSpec("PVC-P4", "PVC Pipe Class B 4\" x 6m", "Kenpipe", "pvc", "4\"", 9.5, 60000, 1850, "pipe", 2.0, 0.003),
    ProductSpec("PVC-B4", "PVC Bend 90 deg 4\"", "Marion Pro", "pvc", "4\"", 0.35, 1500, 280, "fitting", 1.0, 0.005),
    ProductSpec("PVC-T4", "PVC Tee 4\"", "Marion Pro", "pvc", "4\"", 0.45, 1800, 350, "fitting", 1.0, 0.005),
    ProductSpec("PVC-P2", "PVC Waste Pipe 2\" x 6m", "Kenpipe", "pvc", "2\"", 3.2, 15000, 750, "pipe", 1.5, 0.003),
    ProductSpec("PVC-B2", "PVC Bend 2\"", "Marion Pro", "pvc", "2\"", 0.08, 300, 90, "fitting", 0.9, 0.005),
    ProductSpec("GI-E12", "GI Elbow 1/2\"", "Pegler", "gi", "1/2\"", 0.08, 30, 120, "fitting", 1.0, 0.004),
    ProductSpec("GI-N12", "GI Nipple 1/2\"", "Pegler", "gi", "1/2\"", 0.05, 20, 80, "fitting", 0.9, 0.004),
    ProductSpec("GI-U34", "GI Union 3/4\"", "Pegler", "gi", "3/4\"", 0.18, 60, 320, "fitting", 1.1, 0.006),
    ProductSpec("VAL-SC12", "Vado Stop Cock 1/2\" Brass", "Vado", "valves", "1/2\"", 0.32, 150, 1450, "unit", 3.0, 0.015),
    ProductSpec("VAL-SC34", "Vado Stop Cock 3/4\" Brass", "Vado", "valves", "3/4\"", 0.45, 200, 1950, "unit", 3.0, 0.015),
    ProductSpec("VAL-GV1", "Pegler Gate Valve 1\"", "Pegler", "valves", "1\"", 0.6, 300, 2400, "unit", 2.5, 0.012),
    ProductSpec("VAL-FV12", "Float Valve 1/2\" with Ball", "Marion Pro", "valves", "1/2\"", 0.25, 900, 850, "unit", 2.0, 0.03),
    ProductSpec("VAL-PRV", "Vado Pressure Reducing Valve 3/4\"", "Vado", "valves", "3/4\"", 0.7, 350, 6500, "unit", 6.0, 0.02),
    ProductSpec("WH-LZ-AD", "Lorenzetti Advanced Instant Shower 5500W", "Lorenzetti", "water-heating", "5500W", 0.9, 6000, 4800, "unit", 5.0, 0.035),
    ProductSpec("WH-LZ-DU", "Lorenzetti Duo Shower Multi-Temp 7500W", "Lorenzetti", "water-heating", "7500W", 1.1, 7000, 6900, "unit", 7.0, 0.03),
    ProductSpec("WH-IS-MP", "Marion Pro Instant Shower Head 4500W", "Marion Pro", "water-heating", "4500W", 0.7, 5000, 2900, "unit", 4.0, 0.06),
    ProductSpec("WH-INL", "Instant Kitchen Water Heater Tap", "Marion Pro", "water-heating", None, 1.3, 6000, 5600, "unit", 8.0, 0.05),
    ProductSpec("SAN-WC-CC", "Twyford Close-Coupled Toilet Suite", "Twyford", "sanitaryware", None, 32, 180000, 18500, "bulky", 6.0, 0.02),
    ProductSpec("SAN-BAS", "Twyford Wash Basin with Pedestal", "Twyford", "sanitaryware", None, 18, 90000, 9500, "bulky", 6.0, 0.02),
    ProductSpec("SAN-PC", "Toilet Pan Connector 110mm", "Marion Pro", "sanitaryware", "110mm", 0.25, 1500, 450, "unit", 1.5, 0.01),
    ProductSpec("SAN-SEAT", "Soft-Close Toilet Seat", "Marion Pro", "sanitaryware", None, 2.1, 12000, 2800, "unit", 5.0, 0.04),
    ProductSpec("SAN-CFV", "Cistern Fill Valve Bottom Entry", "Marion Pro", "sanitaryware", "1/2\"", 0.3, 800, 950, "unit", 2.0, 0.035),
    ProductSpec("TAP-SM", "Vado Sink Mixer Swivel Spout", "Vado", "taps-mixers", None, 1.6, 3000, 7800, "unit", 7.0, 0.02),
    ProductSpec("TAP-BM", "Vado Basin Mixer Single Lever", "Vado", "taps-mixers", None, 1.2, 2500, 6500, "unit", 6.0, 0.02),
    ProductSpec("TAP-PT", "Pillar Tap 1/2\" Chrome", "Marion Pro", "taps-mixers", "1/2\"", 0.35, 400, 950, "unit", 2.5, 0.03),
    ProductSpec("TAP-BIB", "Garden Bib Tap 1/2\"", "Marion Pro", "taps-mixers", "1/2\"", 0.3, 300, 650, "unit", 2.0, 0.025),
    ProductSpec("ADH-SIL", "Clear Silicone Sealant 280ml", "Sika", "adhesives-sealants", "280ml", 0.33, 400, 450, "consumable", 1.2, 0.005),
    ProductSpec("ADH-TAN", "Tangit PVC Solvent Cement 250g", "Tangit", "adhesives-sealants", "250g", 0.3, 350, 750, "consumable", 1.2, 0.004),
    ProductSpec("ADH-PTFE", "PTFE Thread Seal Tape 12mm", "Marion Pro", "adhesives-sealants", "12mm", 0.02, 30, 50, "consumable", 0.6, 0.002),
    ProductSpec("ADH-HMP", "Plumbers Hemp & Paste Kit", "Marion Pro", "adhesives-sealants", None, 0.25, 300, 350, "consumable", 1.0, 0.004),
    ProductSpec("CON-FX30", "Flexible Connector 1/2\" x 30cm Braided", "Marion Pro", "connectors", "1/2\" x 30cm", 0.1, 150, 280, "consumable", 1.0, 0.02),
    ProductSpec("CON-FX50", "Flexible Connector 1/2\" x 50cm Braided", "Marion Pro", "connectors", "1/2\" x 50cm", 0.13, 200, 350, "consumable", 1.0, 0.02),
    ProductSpec("CON-TK1", "Tank Connector 1\"", "Marion Pro", "connectors", "1\"", 0.15, 150, 450, "unit", 1.2, 0.01),
    ProductSpec("CON-WK", "Tap Washer Assortment Kit", "Marion Pro", "connectors", None, 0.1, 100, 250, "consumable", 0.8, 0.003),
    ProductSpec("TNK-1000", "Roto Water Tank 1000L", "Roto", "tanks-pumps", "1000L", 28, 1100000, 14500, "bulky", 4.0, 0.01, (1, 2, 3)),
    ProductSpec("TNK-5000", "Roto Water Tank 5000L", "Roto", "tanks-pumps", "5000L", 95, 5500000, 52000, "bulky", 6.0, 0.01, (1, 2, 3)),
    ProductSpec("PMP-SF", "Pedrollo Surface Pump PKm60 0.5HP", "Pedrollo", "tanks-pumps", "0.5HP", 6.5, 12000, 13500, "unit", 6.0, 0.03, (1, 2, 3, 9, 10)),
    ProductSpec("PMP-PS", "Pump Pressure Switch with Gauge", "Pedrollo", "tanks-pumps", None, 0.6, 900, 2800, "unit", 2.5, 0.04, (1, 2, 3, 9, 10)),
    ProductSpec("PMP-BH", "Pedrollo Borehole Submersible Pump 1HP", "Pedrollo", "tanks-pumps", "1HP", 15, 30000, 68000, "bulky", 9.0, 0.03, (1, 2, 3)),
    ProductSpec("DRN-BT", "Bottle Trap 1 1/4\"", "Marion Pro", "drainage", "1 1/4\"", 0.25, 1200, 550, "unit", 1.2, 0.01),
    ProductSpec("DRN-FG", "Floor Gully Trap 4\"", "Marion Pro", "drainage", "4\"", 0.8, 3000, 950, "unit", 1.5, 0.008),
    ProductSpec("DRN-SINK", "Stainless Steel Kitchen Sink Single Bowl", "Marion Pro", "drainage", None, 6.5, 40000, 7500, "bulky", 6.0, 0.015),
    ProductSpec("TL-PPRW", "PPR Welding Machine 20-63mm", "Marion Pro", "tools", "20-63mm", 5.5, 15000, 6500, "unit", 5.0, 0.05),
    ProductSpec("TL-PW", "Pipe Wrench 14\"", "Marion Pro", "tools", "14\"", 1.2, 1500, 1600, "unit", 3.0, 0.01),
    ProductSpec("TL-WP", "Wall Plugs & Screws Pack", "Marion Pro", "tools", None, 0.2, 200, 250, "consumable", 0.8, 0.002),
]

# (alias, canonical, kind, sku | None, category_slug | None)
ALIASES = [
    ("stop cork", "Stop Cock 1/2\"", "misspelling", "VAL-SC12", None),
    ("stop cok", "Stop Cock 1/2\"", "misspelling", "VAL-SC12", None),
    ("stopcock", "Stop Cock 1/2\"", "synonym", "VAL-SC12", None),
    ("stop cork 3/4", "Stop Cock 3/4\"", "size_variant", "VAL-SC34", None),
    ("flextube", "Flexible Connector 1/2\" x 30cm", "slang", "CON-FX30", None),
    ("flexi tube", "Flexible Connector 1/2\" x 30cm", "slang", "CON-FX30", None),
    ("flextube 50", "Flexible Connector 1/2\" x 50cm", "size_variant", "CON-FX50", None),
    ("flex pipe", "Flexible Connectors", "slang", None, "connectors"),
    ("tangit", "Tangit PVC Solvent Cement", "brand_shorthand", "ADH-TAN", None),
    ("pvc gum", "Tangit PVC Solvent Cement", "slang", "ADH-TAN", None),
    ("gundi ya pvc", "Tangit PVC Solvent Cement", "slang", "ADH-TAN", None),
    ("instant showa", "Instant Showers", "misspelling", None, "water-heating"),
    ("instant shower", "Instant Showers", "synonym", None, "water-heating"),
    ("lorenzeti", "Lorenzetti Advanced Instant Shower", "misspelling", "WH-LZ-AD", None),
    ("teflon", "PTFE Thread Seal Tape", "synonym", "ADH-PTFE", None),
    ("thread tape", "PTFE Thread Seal Tape", "synonym", "ADH-PTFE", None),
    ("ppr machine", "PPR Welding Machine", "slang", "TL-PPRW", None),
    ("mixer tap", "Taps & Mixers", "synonym", None, "taps-mixers"),
    ("wc connector", "Toilet Pan Connector 110mm", "slang", "SAN-PC", None),
    ("pan connector", "Toilet Pan Connector 110mm", "synonym", "SAN-PC", None),
    ("tanki", "Water Tanks", "slang", None, "tanks-pumps"),
    ("tank 1000", "Roto Water Tank 1000L", "size_variant", "TNK-1000", None),
    ("booster pump", "Pedrollo Surface Pump", "synonym", "PMP-SF", None),
    ("pressure pump", "Pedrollo Surface Pump", "synonym", "PMP-SF", None),
    ("ball cock", "Float Valve 1/2\" with Ball", "synonym", "VAL-FV12", None),
    ("silicon", "Clear Silicone Sealant", "misspelling", "ADH-SIL", None),
    ("gate valve 1 inch", "Pegler Gate Valve 1\"", "size_variant", "VAL-GV1", None),
]

# bundle: (anchor candidates, [(sku, inclusion probability)])
BUNDLES: dict[str, tuple[list[str], list[tuple[str, float]]]] = {
    "instant_shower": (["WH-LZ-AD", "WH-LZ-DU", "WH-IS-MP"],
                       [("ADH-SIL", .80), ("ADH-TAN", .70), ("CON-FX30", .60), ("ADH-PTFE", .50), ("VAL-SC12", .30)]),
    "toilet": (["SAN-WC-CC"], [("SAN-PC", .85), ("CON-FX30", .60), ("SAN-CFV", .30), ("ADH-SIL", .65),
                               ("TL-WP", .50), ("SAN-SEAT", .25)]),
    "ppr_run": (["PPR-P20", "PPR-P25"], [("PPR-E20", .90), ("PPR-T20", .75), ("PPR-S20", .70), ("PPR-V20", .50),
                                         ("PPR-FA20", .55), ("ADH-PTFE", .40)]),
    "pvc_drain": (["PVC-P4", "PVC-P2"], [("PVC-B4", .70), ("PVC-T4", .50), ("ADH-TAN", .85), ("PVC-B2", .45),
                                         ("DRN-FG", .30)]),
    "tank": (["TNK-1000", "TNK-5000"], [("CON-TK1", .85), ("VAL-FV12", .75), ("GI-E12", .50), ("GI-N12", .50),
                                        ("ADH-PTFE", .50)]),
    "kitchen": (["DRN-SINK"], [("TAP-SM", .70), ("DRN-BT", .80), ("CON-FX50", .65), ("ADH-SIL", .70)]),
    "bathroom_tap": (["TAP-BM"], [("CON-FX30", .75), ("DRN-BT", .40), ("ADH-PTFE", .40), ("SAN-BAS", .20)]),
    "pump": (["PMP-SF", "PMP-BH"], [("PMP-PS", .80), ("VAL-GV1", .60), ("GI-U34", .55), ("GI-N12", .45),
                                    ("ADH-HMP", .40)]),
    "repair": (["VAL-SC12", "VAL-SC34", "CON-WK", "TAP-PT", "VAL-PRV", "WH-INL"],
               [("ADH-PTFE", .70), ("CON-WK", .40), ("CON-FX30", .35), ("TAP-BIB", .20)]),
    "tools": (["TL-PPRW", "TL-PW"], [("ADH-PTFE", .30), ("PPR-E20", .30)]),
}
BUNDLE_SEASONAL = {"tank": {1: 1.6, 2: 1.6, 3: 1.5, 9: 1.3, 10: 1.3}, "pump": {1: 1.6, 2: 1.6, 3: 1.5, 9: 1.3, 10: 1.3}}

BUNDLE_PREFERENCE = {
    "retail": {"instant_shower": 3, "toilet": 1.5, "kitchen": 1.5, "bathroom_tap": 2, "repair": 4, "tank": 1.2,
               "pump": .5, "ppr_run": .6, "pvc_drain": .5, "tools": .2},
    "fundi": {"instant_shower": 3, "toilet": 2, "kitchen": 1.5, "bathroom_tap": 2, "repair": 3, "tank": 1,
              "pump": 1, "ppr_run": 3, "pvc_drain": 2, "tools": 1},
    "contractor": {"instant_shower": 1, "toilet": 2.5, "kitchen": 1, "bathroom_tap": 1, "repair": .5, "tank": 2,
                   "pump": 1.5, "ppr_run": 4, "pvc_drain": 4, "tools": 1},
    "corporate": {"instant_shower": 1, "toilet": 2, "kitchen": .5, "bathroom_tap": .8, "repair": 2, "tank": 2,
                  "pump": 2, "ppr_run": 2, "pvc_drain": 2, "tools": .3},
}
KIND_QTY_FACTOR = {"retail": 1.0, "fundi": 1.6, "contractor": 5.0, "corporate": 3.0}
MONTH_FACTOR = {1: 1.15, 2: 1.2, 3: 1.15, 4: .85, 5: .8, 6: .9, 7: .95, 8: 1.0, 9: 1.1, 10: 1.1, 11: 1.05, 12: .75}
WEEKDAY_FACTOR = [1.0, 1.0, 1.0, 1.0, 1.05, .85, .45]  # Mon..Sun

FIRST_NAMES = ["Wanjiku", "Kamau", "Otieno", "Achieng", "Mwangi", "Njeri", "Kiprop", "Chebet", "Mutua", "Mwikali",
               "Omondi", "Akinyi", "Kipchoge", "Jepkosgei", "Wafula", "Nafula", "Hassan", "Amina", "Baraka", "Zawadi",
               "Juma", "Halima", "Mugo", "Wairimu", "Kibet", "Cherono", "Ouma", "Adhiambo", "Nyaga", "Muthoni"]
LAST_NAMES = ["Kariuki", "Odhiambo", "Kipkemboi", "Mwangi", "Wekesa", "Mohamed", "Njoroge", "Ochieng", "Kiplagat",
              "Mutiso", "Wambua", "Owino", "Gitau", "Rotich", "Barasa", "Ali", "Kimani", "Onyango", "Langat", "Ndungu"]
COMPANY_SUFFIXES = ["Construction Ltd", "Builders & Contractors", "Property Management", "Engineering Works",
                    "Hardware & Plumbing", "Estates Ltd"]

LEAD_TEMPLATES = {
    "emergency_leak": ["Pipe burst in the {room}, water everywhere", "Main line leaking near the meter at {place}",
                       "Leaking joint on the {room} supply line"],
    "new_installation": ["Need full plumbing for a new {building}", "First fix plumbing for {n} units at {place}"],
    "bathroom_renovation": ["Renovating {n} bathrooms, need shower, toilet and basin fitted",
                            "Replace old bathtub with shower and new mixer"],
    "borehole_pump": ["Borehole pump replacement, {depth}m depth", "Borehole pump not pumping, needs servicing"],
    "water_tank": ["Install {n} water tanks on a raised stand", "Connect new 5000L tank to the house supply"],
    "drainage_unblock": ["Blocked kitchen drain at {place}", "Manhole blocked and overflowing in the compound"],
    "bulk_supply": ["Quote for {n} lengths PPR 25mm and fittings", "Bulk PVC 4\" pipes and bends for a site at {place}"],
    "maintenance_contract": ["Monthly maintenance for a {building} with {n} units",
                             "Annual plumbing service contract for our offices"],
}
URGENCY_PHRASES = ["urgent", "please come today", "ASAP", "haraka tafadhali", "emergency", "sasa hivi"]
LEAD_BASE_PRIORITY = {"emergency_leak": 1.6, "drainage_unblock": .9, "borehole_pump": .8, "bulk_supply": .6,
                      "new_installation": .4, "bathroom_renovation": .2, "water_tank": .3, "maintenance_contract": .5}
LEAD_BUDGET_MEDIAN = {"emergency_leak": 8000, "drainage_unblock": 6000, "borehole_pump": 120000, "bulk_supply": 250000,
                      "new_installation": 400000, "bathroom_renovation": 180000, "water_tank": 60000,
                      "maintenance_contract": 90000}

VEHICLE_BASE = {"motorbike": 150, "tuktuk": 300, "pickup": 900, "lorry": 3500}
VEHICLE_PER_KM = {"motorbike": 22, "tuktuk": 35, "pickup": 75, "lorry": 160}
VEHICLE_SPEED = {"motorbike": (22, 40), "tuktuk": (15, 25), "pickup": (18, 50), "lorry": (15, 45)}  # (urban, rural) km/h
FOREIGN_IP_POINTS = [(0.3476, 32.5825), (-6.7924, 39.2083), (9.0300, 38.7400)]  # Kampala, Dar es Salaam, Addis Ababa


class Generator:
