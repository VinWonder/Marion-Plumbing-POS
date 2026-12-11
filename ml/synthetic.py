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
    def __init__(self, n_orders: int, n_customers: int, n_leads: int, days: int, seed: int):
        self.rng = np.random.default_rng(seed)
        self.n_orders, self.n_customers, self.n_leads, self.days = n_orders, n_customers, n_leads, days
        self.end = datetime.combine(date.today(), time(0, 0), tzinfo=EAT)
        self.start = self.end - timedelta(days=days)
        self.used_phones: set[str] = set()
        self.used_codes: set[str] = set()

    # ------------------------------------------------------------------ helpers
    def uid(self) -> uuid.UUID:
        return uuid.UUID(bytes=self.rng.bytes(16), version=4)

    def phone(self) -> str:
        while True:
            prefix = "7" if self.rng.random() < 0.85 else "1"
            number = f"+254{prefix}{self.rng.integers(0, 10**8):08d}"
            if number not in self.used_phones:
                self.used_phones.add(number)
                return number

    def code(self, length: int, prefix: str = "") -> str:
        alphabet = np.array(list("ABCDEFGHJKLMNPQRSTUVWXYZ0123456789"))
        while True:
            value = prefix + "".join(self.rng.choice(alphabet, size=length))
            if value not in self.used_codes:
                self.used_codes.add(value)
                return value

    def ip(self, suspicious: bool) -> str:
        if suspicious and self.rng.random() < 0.6:
            first = int(self.rng.choice([185, 45, 102, 197]))
        else:
            first = int(self.rng.choice([41, 105, 154, 196]))
        return f"{first}.{self.rng.integers(1, 255)}.{self.rng.integers(0, 256)}.{self.rng.integers(1, 255)}"

    def choice_weighted(self, items: list[Any], weights: list[float]) -> Any:
        w = np.asarray(weights, dtype=float)
        return items[int(self.rng.choice(len(items), p=w / w.sum()))]

    # ------------------------------------------------------------------ main
    def run(self) -> dict[str, int]:
        counts: dict[str, int] = {}
        with connect() as conn:
            self._reference(conn, counts)
            self._market(conn, counts)
            self._customers(conn, counts)
            self._orders(conn, counts)
            self._leads(conn, counts)
            self._events(conn, counts)
            self._inventory(conn, counts)
        return counts

    # ------------------------------------------------------------------ reference
    def _reference(self, conn, counts: dict[str, int]) -> None:
        self.sub_counties: list[dict[str, Any]] = []
        for (county_id, name, lat, lng, urban, road), demand in zip(SUB_COUNTIES, SUB_COUNTY_DEMAND):
            sid = conn.execute(
                "INSERT INTO sub_counties (county_id, name, centroid_lat, centroid_lng, is_urban, road_access_idx) "
                "VALUES (%s,%s,%s,%s,%s,%s) RETURNING id", (county_id, name, lat, lng, urban, road)).fetchone()[0]
            self.sub_counties.append({"id": sid, "county_id": county_id, "name": name, "lat": lat, "lng": lng,
                                      "urban": urban, "road": road, "demand": demand})
        self.sc_by_name = {s["name"]: s for s in self.sub_counties}
        counts["sub_counties"] = len(self.sub_counties)

        self.branches: list[dict[str, Any]] = []
        for code, name, sc_name, street, lat, lng, wa in BRANCHES:
            bid = conn.execute(
                "INSERT INTO branches (code, name, sub_county_id, street_address, lat, lng, whatsapp_e164) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id",
                (code, name, self.sc_by_name[sc_name]["id"], street, lat, lng, wa)).fetchone()[0]
            self.branches.append({"id": bid, "code": code, "lat": lat, "lng": lng})
        counts["branches"] = len(self.branches)

        brand_ids = {b: conn.execute("INSERT INTO brands (name) VALUES (%s) RETURNING id", (b,)).fetchone()[0]
                     for b in BRANDS}
        self.category_ids: dict[str, int] = {}
        for slug, name, parent in CATEGORIES:
            self.category_ids[slug] = conn.execute(
                "INSERT INTO categories (parent_id, slug, name) VALUES (%s,%s,%s) RETURNING id",
                (self.category_ids.get(parent) if parent else None, slug, name)).fetchone()[0]

        self.products: list[dict[str, Any]] = []
        rows = []
        for spec in PRODUCTS:
            pid = self.uid()
            cost = round(spec.price * float(self.rng.uniform(0.62, 0.80)), 2)
            slug = spec.sku.lower()
            specs = {"material": "brass" if spec.brand in ("Vado", "Pegler") else "mixed", "warranty_months":
                     int(self.rng.choice([0, 6, 12, 24]))}
            if spec.size:
                specs["size"] = spec.size
            rows.append((pid, spec.sku, spec.name, slug, brand_ids[spec.brand], self.category_ids[spec.category],
                         f"{spec.name} - stocked for Kenyan fundis and contractors.", spec.size, spec.weight_kg,
                         spec.volume_cm3, spec.price, cost, json.dumps(specs), self.start - timedelta(days=60)))
            self.products.append({"id": pid, "spec": spec, "cost": cost})
        copy_rows(conn, "products", ["id", "sku", "name", "slug", "brand_id", "category_id", "description",
                                     "size_spec", "weight_kg", "volume_cm3", "base_price_kes", "cost_price_kes",
                                     "specs", "created_at"], rows)
        self.prod_by_sku = {p["spec"].sku: i for i, p in enumerate(self.products)}
        counts["products"] = len(rows)

        alias_rows = [(self.products[self.prod_by_sku[sku]]["id"] if sku else None,
                       self.category_ids[cat] if cat else None, alias, canonical, kind)
                      for alias, canonical, kind, sku, cat in ALIASES]
        counts["product_aliases"] = copy_rows(conn, "product_aliases",
                                              ["product_id", "category_id", "alias", "canonical", "kind"], alias_rows)
        counts["price_history"] = copy_rows(
            conn, "price_history", ["product_id", "price_kes", "source", "effective_from"],
            [(p["id"], p["spec"].price, "manual", self.start - timedelta(days=60)) for p in self.products])

    # ------------------------------------------------------------------ fuel + stock
    def _market(self, conn, counts: dict[str, int]) -> None:
        first_month = date(self.start.year, self.start.month, 1)
        months = []
        d = first_month
        while d <= self.end.date():
            months.append(d)
            d = date(d.year + (d.month // 12), d.month % 12 + 1, 1)
        diesel = 168.0
        self.fuel: list[tuple[date, float, int]] = []
        for m in months:
            diesel = float(np.clip(diesel + self.rng.normal(0, 3.5) + 1.5 * math.sin(m.month / 12 * 2 * math.pi),
                                   150, 195))
            fid = conn.execute(
                "INSERT INTO fuel_price_index (region, effective_from, diesel_kes_per_l, petrol_kes_per_l) "
                "VALUES ('Nairobi', %s, %s, %s) RETURNING id", (m, round(diesel, 2), round(diesel + 14.5, 2))
            ).fetchone()[0]
            self.fuel.append((m, round(diesel, 2), fid))
        counts["fuel_price_index"] = len(self.fuel)

        # Weekly stock levels per branch/product with occasional supply shocks.
        self.n_weeks = self.days // 7 + 2
        self.stock = np.zeros((len(self.branches), len(self.products), self.n_weeks), dtype=int)
        snapshot_rows = []
        for b_idx, branch in enumerate(self.branches):
            branch_scale = 1.0 if branch["code"] in ("NYM", "IND") else 0.45
            for p_idx, prod in enumerate(self.products):
                spec = prod["spec"]
                target = {"pipe": 160, "fitting": 600, "consumable": 220, "unit": 45, "bulky": 14}[spec.qty_class]
                target = max(3, int(target * branch_scale))
                shock_left = 0
                for w in range(self.n_weeks):
                    if shock_left == 0 and self.rng.random() < 0.05:
                        shock_left = int(self.rng.integers(1, 4))
                    if shock_left > 0:
                        level = int(self.rng.integers(0, 4))
                        shock_left -= 1
                    else:
                        level = int(target * self.rng.uniform(0.35, 1.25))
                    self.stock[b_idx, p_idx, w] = level
                    snapshot_rows.append((self.start.date() + timedelta(days=7 * w), branch["id"], prod["id"], level))
        counts["inventory_snapshots"] = copy_rows(
            conn, "inventory_snapshots", ["snapshot_date", "branch_id", "product_id", "quantity_on_hand"],
            snapshot_rows)

    def diesel_at(self, ts: datetime) -> tuple[float, int]:
        current = self.fuel[0]
        for entry in self.fuel:
            if entry[0] <= ts.date():
                current = entry
        return current[1], current[2]

    def nearest_branch(self, lat: float, lng: float) -> int:
        dists = [haversine_km(lat, lng, b["lat"], b["lng"]) for b in self.branches]
        return int(np.argmin(dists))

    # ------------------------------------------------------------------ customers
    def _customers(self, conn, counts: dict[str, int]) -> None:
        kinds = ["retail", "fundi", "contractor", "corporate"]
        self.customers: list[dict[str, Any]] = []
        demand = [s["demand"] for s in self.sub_counties]
        for _ in range(self.n_customers):
            kind = self.choice_weighted(kinds, [0.50, 0.32, 0.13, 0.05])
            sc = self.choice_weighted(self.sub_counties, demand)
            activity = float(self.rng.lognormal(0, 0.9)) * {"retail": 1, "fundi": 2.2, "contractor": 3,
                                                            "corporate": 2}[kind]
            self.customers.append(self._new_customer(kind, sc, activity))
        counts["customers_regular"] = len(self.customers)

    def _new_customer(self, kind: str, sc: dict[str, Any], activity: float) -> dict[str, Any]:
        first, last = self.rng.choice(FIRST_NAMES), self.rng.choice(LAST_NAMES)
        name = f"{first} {last}"
        if kind == "corporate":
            name = f"{last} {self.rng.choice(COMPANY_SUFFIXES)}"
        jitter = 0.02 if sc["urban"] else 0.08
        devices = [self.code(16, "fp_") for _ in range(int(self.rng.integers(1, 3)))]
        return {"id": self.uid(), "kind": kind, "sc": sc, "name": name, "phone": self.phone(),
                "email": f"{first.lower()}.{last.lower()}{self.rng.integers(1, 9999)}@example.co.ke"
                if self.rng.random() < 0.4 else None,
                "activity": activity, "devices": devices, "address_id": None,
                "addr_lat": sc["lat"] + float(self.rng.normal(0, jitter)),
                "addr_lng": sc["lng"] + float(self.rng.normal(0, jitter)),
                "created_at": None, "order_times": []}

    # ------------------------------------------------------------------ orders
    def _order_days(self, n: int) -> np.ndarray:
        weights = []
        for d in range(self.days):
            day = self.start + timedelta(days=d)
            weights.append(MONTH_FACTOR[day.month] * WEEKDAY_FACTOR[day.weekday()] * (1 + 0.4 * d / self.days))
        w = np.asarray(weights)
        return self.rng.choice(self.days, size=n, p=w / w.sum())

    def _compose_basket(self, kind: str, ts: datetime, fraud: bool) -> dict[int, int]:
        basket: dict[int, int] = {}
        if fraud and self.rng.random() < 0.7:
            pool = ["WH-LZ-DU", "WH-LZ-AD", "PMP-SF", "PMP-BH", "TAP-SM", "TAP-BM", "TL-PPRW", "VAL-PRV"]
            for sku in self.rng.choice(pool, size=int(self.rng.integers(1, 4)), replace=False):
                basket[self.prod_by_sku[str(sku)]] = int(self.rng.integers(2, 7))
            return basket
        prefs = BUNDLE_PREFERENCE[kind]
        names = list(prefs)
        weights = [prefs[n] * BUNDLE_SEASONAL.get(n, {}).get(ts.month, 1.0) for n in names]
        n_bundles = int(self.rng.choice([0, 1, 2], p=[0.06, 0.74, 0.20]))
        chosen = set()
        for _ in range(n_bundles):
            chosen.add(self.choice_weighted(names, weights))
        qty_factor = KIND_QTY_FACTOR[kind]
        for bundle in chosen:
            anchors, extras = BUNDLES[bundle]
            items = [str(self.rng.choice(anchors))] + [sku for sku, p in extras if self.rng.random() < p]
            for sku in items:
                basket.setdefault(self.prod_by_sku[sku], 0)
        for _ in range(int(self.rng.choice([0, 1, 2], p=[0.55, 0.33, 0.12])) + (1 if n_bundles == 0 else 0)):
            basket.setdefault(int(self.rng.integers(0, len(self.products))), 0)
        for p_idx in basket:
            q_class = self.products[p_idx]["spec"].qty_class
            base = {"pipe": self.rng.integers(1, 5), "fitting": self.rng.integers(2, 11),
                    "consumable": self.rng.integers(1, 4), "unit": self.rng.integers(1, 3),
                    "bulky": 1}[q_class]
            factor = qty_factor if q_class in ("pipe", "fitting", "consumable") else max(1.0, qty_factor / 2.5)
            basket[p_idx] = max(1, int(round(float(base) * factor * float(self.rng.uniform(0.7, 1.3)))))
        return basket

    def _realised_price(self, p_idx: int, b_idx: int, ts: datetime, qty: int, kind: str) -> float:
        spec = self.products[p_idx]["spec"]
        week = min((ts - self.start).days // 7, self.n_weeks - 1)
        stock = self.stock[b_idx, p_idx, week]
        scarcity = 1.0 / (1.0 + stock / 5.0)
        season = MONTH_FACTOR[ts.month] * (1.5 if ts.month in spec.peak_months else 1.0)
        diesel, _ = self.diesel_at(ts)
        mult = 1.0 + 0.12 * scarcity + 0.08 * (season - 1.0) + 0.35 * (diesel / 170.0 - 1.0)
        if qty >= 25:
            mult -= 0.08
        elif qty >= 10:
            mult -= 0.05
        if kind == "contractor":
            mult -= 0.02
        mult += float(self.rng.normal(0, 0.012))
        mult = float(np.clip(mult, 0.88, 1.25))
        price = max(spec.price * mult, self.products[p_idx]["cost"] * 1.05)
        return round_shelf_price(price, spec.price)

    def _orders(self, conn, counts: dict[str, int]) -> None:
        n_fraud = int(self.n_orders * 0.03)
        flags = np.array([True] * n_fraud + [False] * (self.n_orders - n_fraud))
        self.rng.shuffle(flags)
        day_idx = np.sort(self._order_days(self.n_orders))
        activities = np.array([c["activity"] for c in self.customers])
        activities = activities / activities.sum()
        mule_phones = [self.phone() for _ in range(25)]
        fraud_devices = [self.code(16, "fp_") for _ in range(15)]
        legit_hours = np.arange(24)
        legit_hour_w = np.array([.3, .2, .1, .1, .2, .5, 2, 5, 8, 10, 10, 9, 8, 8, 9, 9, 8, 7, 5, 4, 3, 2, 1, .6],
                                dtype=float)
        fraud_hour_w = np.array([5, 6, 6, 5, 4, 3, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 2, 3, 3, 3, 4, 4, 5], dtype=float)

        order_rows, item_rows, pay_rows, delivery_rows, return_rows, label_rows, address_rows = [], [], [], [], [], [], []
        self.order_log: list[dict[str, Any]] = []
        last_ts = self.end - timedelta(minutes=1)

        for i in range(self.n_orders):
            fraud = bool(flags[i])
            day = self.start + timedelta(days=int(day_idx[i]))
            if fraud:
                hour = int(self.rng.choice(24, p=fraud_hour_w / fraud_hour_w.sum()))
            else:
                hour = int(self.rng.choice(legit_hours, p=legit_hour_w / legit_hour_w.sum()))
            ts = min(day + timedelta(hours=hour, minutes=int(self.rng.integers(0, 60)),
                                     seconds=int(self.rng.integers(0, 60))), last_ts)

            # Fraud mix: ~55% throwaway accounts, ~45% account takeover of a real customer.
            account_takeover = fraud and self.rng.random() >= 0.55
            if fraud and not account_takeover:
                cust = self._new_customer("retail", self.choice_weighted(self.sub_counties,
                                                                         [s["demand"] for s in self.sub_counties]), 0)
                cust["created_at"] = ts - timedelta(hours=float(self.rng.uniform(0.2, 40)))
                cust["fraud_only"] = True
                self.customers.append(cust)
            else:
                cust = self.customers[int(self.rng.choice(self.n_customers, p=activities))]
            cust["order_times"].append(ts)
            kind = cust["kind"]

            channel = self.choice_weighted(["web", "whatsapp", "phone", "pos"], [0.6, 0.3, 0.05, 0.05])
            pickup = channel == "pos" or (not fraud and self.rng.random() < 0.22)
            if fraud:
                pickup = False
                dest = (self.choice_weighted(self.sub_counties, [1.0] * len(self.sub_counties))
                        if self.rng.random() < 0.5 else cust["sc"])
            else:
                dest = cust["sc"] if self.rng.random() < 0.85 else self.choice_weighted(
                    self.sub_counties, [s["demand"] for s in self.sub_counties])

            if cust["address_id"] is None:
                cust["address_id"] = len(address_rows) + 1
                address_rows.append((cust["id"], cust["sc"]["id"], "Home" if kind == "retail" else "Site",
                                     f"Plot {self.rng.integers(1, 900)}, {cust['sc']['name']}",
                                     cust["addr_lat"], cust["addr_lng"], True, self.start - timedelta(days=30)))
            if pickup:
                b_idx = self.nearest_branch(cust["addr_lat"], cust["addr_lng"])
                address_id, dest_sc_id = None, None
            elif dest["id"] == cust["sc"]["id"]:
                b_idx = self.nearest_branch(cust["addr_lat"], cust["addr_lng"])
                address_id, dest_sc_id = cust["address_id"], dest["id"]
            else:
                b_idx = self.nearest_branch(dest["lat"], dest["lng"])
                address_rows.append((cust["id"], dest["id"], "Site", f"Site near {dest['name']} market",
                                     dest["lat"] + float(self.rng.normal(0, 0.02)),
                                     dest["lng"] + float(self.rng.normal(0, 0.02)), False,
                                     self.start - timedelta(days=30)))
                address_id, dest_sc_id = len(address_rows), dest["id"]
            branch = self.branches[b_idx]

            basket = self._compose_basket(kind, ts, fraud)
            order_id = self.uid()
            subtotal = weight = volume = 0.0
            lines = []
            for line_no, (p_idx, qty) in enumerate(basket.items(), start=1):
                spec = self.products[p_idx]["spec"]
                price = self._realised_price(p_idx, b_idx, ts, qty, kind)
                item_rows.append((order_id, line_no, self.products[p_idx]["id"], qty, spec.price, price))
                subtotal += qty * price
                weight += qty * spec.weight_kg
                volume += qty * spec.volume_cm3
                lines.append((p_idx, qty, price))

            # IP geolocation
            if (fraud and self.rng.random() < 0.55) or (not fraud and self.rng.random() < 0.03):  # VPNs, travel
                if self.rng.random() < 0.4:
                    ip_lat, ip_lng = FOREIGN_IP_POINTS[int(self.rng.integers(0, len(FOREIGN_IP_POINTS)))]
                else:
                    far = self.choice_weighted(self.sub_counties, [1.0] * len(self.sub_counties))
                    ip_lat, ip_lng = far["lat"], far["lng"]
            elif self.rng.random() < 0.15:  # mobile carrier gateways geolocate to Nairobi
                ip_lat, ip_lng = -1.2864, 36.8172
            else:
                ip_lat, ip_lng = cust["addr_lat"], cust["addr_lng"]
            ip_lat += float(self.rng.normal(0, 0.03))
            ip_lng += float(self.rng.normal(0, 0.03))
            device = (str(self.rng.choice(fraud_devices)) if fraud and self.rng.random() < 0.5
                      else str(self.rng.choice(cust["devices"])))

            # Status
            age_days = (self.end - ts).total_seconds() / 86400
            if fraud:
                status = self.choice_weighted(["refunded", "delivered", "cancelled"], [0.5, 0.3, 0.2])
            elif age_days < 1:
                status = self.choice_weighted(["paid", "processing"], [0.5, 0.5])
            elif age_days < 3:
                status = self.choice_weighted(["dispatched", "delivered"], [0.5, 0.5])
            else:
                status = self.choice_weighted(["delivered", "cancelled"], [0.96, 0.04])

            # Delivery
            delivery_fee = 0.0
            delivered_at = None
            if dest_sc_id is not None:
                sc = dest if dest_sc_id == dest["id"] else cust["sc"]
                to_lat = cust["addr_lat"] if address_id == cust["address_id"] else dest["lat"]
                to_lng = cust["addr_lng"] if address_id == cust["address_id"] else dest["lng"]
                distance = estimate_road_km(branch["lat"], branch["lng"], to_lat, to_lng, sc["road"])
                vehicle = vehicle_class(weight, volume, distance)
                diesel, fuel_id = self.diesel_at(ts)
                cost = (VEHICLE_BASE[vehicle] + VEHICLE_PER_KM[vehicle] * distance * (diesel / 170.0)
                        * (0.85 + 0.15 * sc["road"]) + 1.8 * weight ** 0.85 + (0 if sc["urban"] else 250))
                cost = max(100.0, cost * float(self.rng.normal(1.0, 0.07)))
                quoted = float(round(cost * 1.12 / 10) * 10)
                delivery_fee = quoted
                if status != "cancelled":
                    dispatched = ts + timedelta(hours=float(self.rng.uniform(1, 20)))
                    speed = VEHICLE_SPEED[vehicle][0 if sc["urban"] else 1]
                    transit = distance / speed + float(self.rng.gamma(2.0, 0.6)) * sc["road"]
                    delivered = dispatched + timedelta(hours=transit)
                    complete = status in ("delivered", "refunded") and delivered < self.end
                    if status in ("paid", "processing") or dispatched >= self.end:
                        dispatched = None
                    delivered_at = delivered if complete else None
                    delivery_rows.append((self.uid(), order_id, branch["id"], dest_sc_id, round(distance, 2),
                                          round(max(weight, 0.01), 3), round(volume, 2), fuel_id, vehicle, quoted,
                                          round(cost, 2) if complete else None,
                                          dispatched if dispatched or complete else None, delivered_at))
            elif status in ("delivered", "refunded"):
                delivered_at = ts + timedelta(hours=float(self.rng.uniform(0.3, 3)))

            discount = round(subtotal * 0.05, 2) if (not fraud and self.rng.random() < 0.05) else 0.0

            # Payments
            method = "mpesa_stk"
            if channel == "pos":
                method = self.choice_weighted(["cash", "mpesa_c2b"], [0.5, 0.5])
            elif kind == "corporate" and self.rng.random() < 0.5:
                method = "bank_transfer"
            elif self.rng.random() < 0.08:
                method = "mpesa_c2b"
            amount = round(subtotal + delivery_fee - discount, 2)
            paid_at = None
            if fraud:
                n_failed = int(self.rng.choice([0, 1, 2, 3, 4], p=[0.3, 0.25, 0.2, 0.15, 0.1]))
                if account_takeover and self.rng.random() < 0.6:   # SIM-swap: pays from the victim's own line
                    payers = [cust["phone"]]
                else:
                    payers = [str(self.rng.choice(mule_phones)) for _ in range(int(self.rng.integers(1, 3)))]
            else:
                n_failed = int(self.rng.choice([0, 1, 2], p=[0.86, 0.12, 0.02])) if method == "mpesa_stk" else 0
                payers = [cust["phone"] if self.rng.random() < 0.9 else self.phone()]
            attempt_ts = ts + timedelta(seconds=int(self.rng.integers(20, 90)))
            for attempt in range(n_failed + 1):
                payer = payers[attempt % len(payers)]
                final = attempt == n_failed
                if final and status == "cancelled" and not fraud:
                    p_status, code, desc = "cancelled", 1032, "Request cancelled by user"
                elif final:
                    p_status, code, desc = "success", 0, "The service request is processed successfully."
                else:
                    p_status, code, desc = self.choice_weighted(
                        [("failed", 2001, "The initiator information is invalid."),
                         ("failed", 1, "The balance is insufficient for the transaction."),
                         ("timeout", 1037, "DS timeout user cannot be reached"),
                         ("cancelled", 1032, "Request cancelled by user")],
                        [0.35, 0.25, 0.2, 0.2] if fraud else [0.05, 0.25, 0.35, 0.35])
                is_mpesa = method.startswith("mpesa")
                completed = attempt_ts + timedelta(seconds=int(self.rng.integers(8, 45)))
                pay_rows.append((
                    self.uid(), order_id, method, p_status, amount, payer if is_mpesa or method == "cash" else None,
                    self.code(14, "MR-") if method == "mpesa_stk" else None,
                    self.code(20, "ws_CO_") if method == "mpesa_stk" else None,
                    self.code(10) if is_mpesa and p_status == "success" else None,
                    code if is_mpesa else None, desc if is_mpesa else None, attempt_ts, completed))
                if p_status == "success":
                    paid_at = completed
                attempt_ts = completed + timedelta(seconds=int(self.rng.integers(15, 300)))

            whatsapp_payload = None
            if channel == "whatsapp":
                whatsapp_payload = json.dumps({"lines": [{"sku": self.products[p]["spec"].sku, "qty": q, "unit_price": pr}
                                                         for p, q, pr in lines],
                                               "delivery_fee": delivery_fee, "total": amount})
            order_rows.append((order_id, cust["id"], branch["id"], address_id, dest_sc_id, channel, status,
                               round(subtotal, 2), delivery_fee, discount, round(weight, 3), self.ip(fraud),
                               round(ip_lat, 5), round(ip_lng, 5), device, whatsapp_payload, ts, paid_at, ts))

            # Returns (defects and wrong sizes) after delivery
            if delivered_at is not None and not fraud:
                for p_idx, qty, price in lines:
                    spec = self.products[p_idx]["spec"]
                    if self.rng.random() < spec.defect_rate + 0.004:
                        r_qty = int(self.rng.integers(1, qty + 1))
                        created = delivered_at + timedelta(days=float(self.rng.uniform(0.5, 14)))
                        if created < self.end:
                            reason = self.choice_weighted(
                                ["defective", "wrong_size", "wrong_item", "not_needed", "damaged_in_transit"],
                                [spec.defect_rate * 40, 1.0, 0.4, 0.5, 0.3])
                            return_rows.append((order_id, self.products[p_idx]["id"], r_qty, reason,
                                                round(r_qty * price, 2), created))

            if fraud:
                label_rows.append((order_id, True, self.choice_weighted(["chargeback", "mpesa_reversal",
                                                                         "manual_review"], [0.4, 0.4, 0.2]),
                                   "Synthetic fraud case", ts + timedelta(days=float(self.rng.uniform(2, 25)))))
            elif self.rng.random() < 0.05:
                label_rows.append((order_id, False, "confirmed_legit", None, ts + timedelta(days=2)))

            self.order_log.append({"id": order_id, "customer": cust, "ts": ts, "channel": channel,
                                   "lines": lines, "status": status, "ip_lat": ip_lat, "ip_lng": ip_lng})

        # Customers must exist before their first order.
        for cust in self.customers:
            if cust["created_at"] is None:
                if cust["order_times"]:
                    first = min(cust["order_times"])
                    lead_days = (float(self.rng.uniform(0.01, 2)) if self.rng.random() < 0.2   # sign up and buy
                                 else float(self.rng.uniform(2, 240)))
                    cust["created_at"] = first - timedelta(days=lead_days)
                else:
                    cust["created_at"] = self.start + timedelta(days=float(self.rng.uniform(0, self.days)))
        customer_rows = []
        for c in self.customers:
            kra = (f"P{self.rng.integers(0, 10**9):09d}{self.rng.choice(list('ABCDEFGHJKLMNPQRSTUVWXYZ'))}"
                   if c["kind"] == "corporate" else None)
            customer_rows.append((c["id"], c["phone"], c["email"], c["name"], c["kind"], kra, c["sc"]["id"],
                                  bool(self.rng.random() < 0.3), c["created_at"], c["created_at"]))
        counts["customers"] = copy_rows(conn, "customers", ["id", "phone_e164", "email", "full_name", "kind", "kra_pin",
                                                            "default_sub_county_id", "marketing_opt_in", "created_at",
                                                            "updated_at"], customer_rows)
        counts["customer_addresses"] = copy_rows(
            conn, "customer_addresses", ["customer_id", "sub_county_id", "label", "address_line", "lat", "lng",
                                         "is_default", "created_at"], address_rows)
        counts["orders"] = copy_rows(
            conn, "orders", ["id", "customer_id", "fulfillment_branch_id", "delivery_address_id",
                             "delivery_sub_county_id", "channel", "status", "subtotal_kes", "delivery_fee_kes",
                             "discount_kes", "total_weight_kg", "client_ip", "ip_geo_lat", "ip_geo_lng",
                             "device_fingerprint", "whatsapp_payload", "placed_at", "paid_at", "updated_at"],
            order_rows)
        counts["order_items"] = copy_rows(conn, "order_items", ["order_id", "line_no", "product_id", "quantity",
                                                                "base_price_kes", "unit_price_kes"], item_rows)
        counts["payments"] = copy_rows(
            conn, "payments", ["id", "order_id", "method", "status", "amount_kes", "payer_phone_e164",
                               "merchant_request_id", "checkout_request_id", "mpesa_receipt_number", "result_code",
                               "result_desc", "initiated_at", "completed_at"], pay_rows)
        counts["deliveries"] = copy_rows(
            conn, "deliveries", ["id", "order_id", "origin_branch_id", "destination_sub_county_id", "distance_km",
                                 "package_weight_kg", "package_volume_cm3", "fuel_index_id", "vehicle_class",
                                 "quoted_fee_kes", "actual_cost_kes", "dispatched_at", "delivered_at"], delivery_rows)
        counts["returns"] = copy_rows(conn, "returns", ["order_id", "product_id", "quantity", "reason", "refund_kes",
                                                        "created_at"], return_rows)
        counts["fraud_labels"] = copy_rows(conn, "fraud_labels", ["order_id", "is_fraud", "source", "notes",
                                                                  "labeled_at"], label_rows)

    # ------------------------------------------------------------------ leads
    def _leads(self, conn, counts: dict[str, int]) -> None:
        types = list(LEAD_TEMPLATES)
        type_w = [1.6, 1.0, 0.9, 0.5, 0.8, 1.1, 0.7, 0.4]
        regular = [c for c in self.customers if not c.get("fraud_only")]
        rows = []
        for _ in range(self.n_leads):
            stype = self.choice_weighted(types, type_w)
            cust = regular[int(self.rng.integers(0, len(regular)))] if self.rng.random() < 0.5 else None
            sc = cust["sc"] if cust else self.choice_weighted(self.sub_counties,
                                                               [s["demand"] for s in self.sub_counties])
            created = self.start + timedelta(days=float(self.rng.uniform(0, self.days - 0.1)))
            if cust is not None and cust["created_at"] > created:
                created = cust["created_at"] + timedelta(hours=float(self.rng.uniform(1, 72)))
                if created >= self.end:
                    created = self.end - timedelta(hours=1)
            text = str(self.rng.choice(LEAD_TEMPLATES[stype])).format(
                room=self.rng.choice(["kitchen", "bathroom", "ceiling", "compound"]),
                place=sc["name"], building=self.rng.choice(["apartment block", "maisonette", "school", "hotel"]),
                n=int(self.rng.integers(2, 40)), depth=int(self.rng.integers(60, 250)))
            urgent_p = 0.65 if stype in ("emergency_leak", "drainage_unblock") else 0.12
            urgent = self.rng.random() < urgent_p
            if urgent:
                text += ", " + str(self.rng.choice(URGENCY_PHRASES))
            budget = (round(float(self.rng.lognormal(math.log(LEAD_BUDGET_MEDIAN[stype]), 0.7)), -2)
                      if self.rng.random() < 0.8 else None)
            attachments = int(self.rng.choice([0, 1, 2, 3], p=[0.55, 0.25, 0.12, 0.08]))
            channel = self.choice_weighted(["web", "whatsapp", "phone"], [0.45, 0.45, 0.10])
            score = (LEAD_BASE_PRIORITY[stype] + 0.9 * urgent + 0.5 * (budget is not None and budget > 250_000)
                     + 0.3 * (budget is not None and budget > 1_000_000) + 0.25 * (attachments > 0)
                     + 0.4 * (cust is not None and cust["kind"] in ("contractor", "corporate"))
                     + float(self.rng.normal(0, 0.45)))
            priority = "high" if score > 1.6 else "medium" if score > 0.8 else "low"
            response_h = {"high": 0.5, "medium": 4, "low": 20}[priority] * float(self.rng.uniform(0.3, 2.0))
            first_response = created + timedelta(hours=response_h)
            status = self.choice_weighted(["contacted", "quoted", "won", "lost"], [0.2, 0.3, 0.3, 0.2])
            rows.append((self.uid(), cust["id"] if cust else None, cust["name"] if cust else
                         f"{self.rng.choice(FIRST_NAMES)} {self.rng.choice(LAST_NAMES)}",
                         cust["phone"] if cust else self.phone(), sc["id"], stype, text, budget, channel,
                         attachments, priority, status, created, first_response if first_response < self.end else None))
        counts["quote_requests"] = copy_rows(
            conn, "quote_requests", ["id", "customer_id", "contact_name", "contact_phone_e164", "sub_county_id",
                                     "service_type", "description", "estimated_budget_kes", "channel",
                                     "attachments_count", "priority", "status", "created_at", "first_response_at"],
            rows)

    # ------------------------------------------------------------------ clickstream
    def _events(self, conn, counts: dict[str, int]) -> None:
        rows = []
        purchases = np.zeros(len(self.products))
        for order in self.order_log:
            if order["channel"] in ("pos", "phone"):
                continue
            session = self.uid()
            cust = order["customer"]
            ts = order["ts"]
            base = dict(session=session, customer=cust["id"], ip_lat=round(order["ip_lat"], 5),
                        ip_lng=round(order["ip_lng"], 5))
            for p_idx, qty, _price in order["lines"]:
                purchases[p_idx] += 1
                pid = self.products[p_idx]["id"]
                for _ in range(int(self.rng.integers(1, 4))):
                    rows.append(self._event(base, pid, "product_view", ts - timedelta(
                        minutes=float(self.rng.uniform(5, 4000)))))
                rows.append(self._event(base, pid, "add_to_cart", ts - timedelta(minutes=float(self.rng.uniform(1, 5)))))
                rows.append(self._event(base, pid, "purchase", ts, {"qty": qty}))
            final_kind = "whatsapp_export" if order["channel"] == "whatsapp" else "checkout_start"
            rows.append(self._event(base, None, final_kind, ts - timedelta(seconds=30)))

        # Non-converting browsing: products differ in browse appeal (drives view-to-purchase ratio).
        for p_idx, prod in enumerate(self.products):
            n_views = int(purchases[p_idx] * prod["spec"].appeal * float(self.rng.uniform(1.5, 3.0))) + 20
            for _ in range(n_views):
                ts = self.start + timedelta(seconds=float(self.rng.uniform(0, self.days * 86400 - 1)))
                customer = None
                if self.rng.random() < 0.3:
                    customer = self.customers[int(self.rng.integers(0, self.n_customers))]
                    if customer["created_at"] > ts:
                        customer = None
                sc = self.choice_weighted(self.sub_counties, [s["demand"] for s in self.sub_counties])
                base = dict(session=self.uid(), customer=customer["id"] if customer else None,
                            ip_lat=round(sc["lat"], 5), ip_lng=round(sc["lng"], 5))
                rows.append(self._event(base, prod["id"], "product_view", ts))
                if self.rng.random() < 0.06:
                    rows.append(self._event(base, prod["id"], "stock_alert_view", ts + timedelta(seconds=20)))

        queries = [a[0] for a in ALIASES] + [p.name.lower() for p in PRODUCTS[:20]] + ["ppr 20mm", "pvc 4 inch"]
        for _ in range(max(2000, self.n_orders // 2)):
            ts = self.start + timedelta(seconds=float(self.rng.uniform(0, self.days * 86400 - 1)))
            sc = self.choice_weighted(self.sub_counties, [s["demand"] for s in self.sub_counties])
            base = dict(session=self.uid(), customer=None, ip_lat=round(sc["lat"], 5), ip_lng=round(sc["lng"], 5))
            rows.append(self._event(base, None, "search", ts, query=str(self.rng.choice(queries))))
        rows = [r for r in rows if r[-1] >= self.start - timedelta(days=5)]
        counts["user_events"] = copy_rows(
            conn, "user_events", ["session_id", "customer_id", "product_id", "kind", "search_query", "ip_address",
                                  "geo_lat", "geo_lng", "user_agent", "properties", "occurred_at"], rows)

    def _event(self, base: dict[str, Any], product_id: uuid.UUID | None, kind: str, ts: datetime,
               props: dict[str, Any] | None = None, query: str | None = None) -> tuple:
        agent = "Mozilla/5.0 (Linux; Android 14) Chrome/130.0 Mobile" if self.rng.random() < 0.78 else \
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/130.0"
        return (base["session"], base["customer"], product_id, kind, query, self.ip(False), base["ip_lat"],
                base["ip_lng"], agent, json.dumps(props or {}), ts)

    # ------------------------------------------------------------------ current inventory
    def _inventory(self, conn, counts: dict[str, int]) -> None:
        rows = []
        last_week = min(self.days // 7, self.n_weeks - 1)
        for b_idx, branch in enumerate(self.branches):
            for p_idx, prod in enumerate(self.products):
                on_hand = int(self.stock[b_idx, p_idx, last_week])
                if branch["code"] == "NYM" and self.rng.random() < 0.15:
                    on_hand = int(self.rng.integers(1, 6))   # drives "Only 3 left at Nyamakima" banners
                reorder = {"pipe": 30, "fitting": 80, "consumable": 40, "unit": 6, "bulky": 3}[prod["spec"].qty_class]
                rows.append((branch["id"], prod["id"], on_hand, 0, reorder))
        counts["inventory"] = copy_rows(conn, "inventory", ["branch_id", "product_id", "quantity_on_hand",
                                                            "quantity_reserved", "reorder_level"], rows)


def generate(n_orders: int = 9000, n_customers: int = 1600, n_leads: int = 1500, days: int = 540,
             seed: int = 42) -> dict[str, int]:
    return Generator(n_orders=n_orders, n_customers=n_customers, n_leads=n_leads, days=days, seed=seed).run()
