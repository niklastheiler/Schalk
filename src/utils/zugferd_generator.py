"""
Generates the structured invoice data (UN/CEFACT CII, EN 16931) for
- ZUGFeRD / Factur-X (profile EN 16931, embedded into the PDF/A-3)
- XRechnung 3.0 (CII syntax, pure XML; required by public authorities and accepted for B2B)
"""
import logging
from datetime import datetime, timedelta
from decimal import Decimal
from typing import List
from drafthorse.models.document import Document
from drafthorse.models.note import IncludedNote
from drafthorse.models.accounting import ApplicableTradeTax, CategoryTradeTax, TradeAllowanceCharge
from drafthorse.models.party import TaxRegistration
from drafthorse.models.payment import PaymentMeans, PaymentTerms
from drafthorse.models.tradelines import AllowanceCharge, LineItem
from src.utils.calculations import CENT, tax_breakdown, round_money
from src.utils.text import payment_terms_text
from src.utils.tax import vat_category
from src.utils.vehicle import vehicle_text

GUIDELINE_EN16931 = "urn:cen.eu:en16931:2017"
GUIDELINE_XRECHNUNG = "urn:cen.eu:en16931:2017#compliant#urn:xeinkauf.de:kosit:xrechnung_3.0"
BUSINESS_PROCESS = "urn:fdc:peppol.eu:2017:poacc:billing:01:1.0"

# UN/ECE Rec. 20 unit codes; units not listed are sent as C62 ("one", i.e. piece)
UNIT_CODES = {
    "stück": "C62", "stk": "C62", "stk.": "C62", "st": "C62", "st.": "C62", "stck": "C62", "stck.": "C62",
    "minute": "MIN", "minuten": "MIN", "min": "MIN", "min.": "MIN",
    "stunde": "HUR", "stunden": "HUR", "std": "HUR", "std.": "HUR", "h": "HUR",
    "tag": "DAY", "tage": "DAY", "woche": "WEE", "wochen": "WEE",
    "monat": "MON", "monate": "MON", "jahr": "ANN", "jahre": "ANN",
    "kg": "KGM", "kilogramm": "KGM", "g": "GRM", "gramm": "GRM", "t": "TNE", "tonne": "TNE", "tonnen": "TNE",
    "mm": "MMT", "millimeter": "MMT", "cm": "CMT", "zentimeter": "CMT", "m": "MTR", "meter": "MTR",
    "km": "KMT", "kilometer": "KMT",
    "m²": "MTK", "m2": "MTK", "qm": "MTK", "quadratmeter": "MTK",
    "m³": "MTQ", "m3": "MTQ", "kubikmeter": "MTQ",
    "ml": "MLT", "milliliter": "MLT", "l": "LTR", "liter": "LTR",
    "kwh": "KWH", "kilowattstunde": "KWH", "kilowattstunden": "KWH",
    "paar": "PR", "set": "SET", "satz": "SET",
    "pauschal": "LS", "pauschale": "LS", "psch": "LS", "psch.": "LS",
}

def country_code(code) -> str:
    return (code or "DE").strip().upper()


def _dec(value) -> Decimal:
    """Amount with exactly two decimals (19.00 instead of 19.0), as every receiving system expects it."""
    return Decimal(str(round_money(value))).quantize(CENT)


def _date(value):
    return value.date() if isinstance(value, datetime) else value


def xrechnung_problems(db_controller, invoice) -> List[str]:
    """Additional German XRechnung rules (BR-DE-*) on top of EN 16931."""
    seller = db_controller.seller_of(invoice)
    buyer = db_controller.buyer_of(invoice)
    problems = []
    if not (seller.get("first_name") or seller.get("last_name")):
        problems.append("Ansprechpartner (Vor-/Nachname) in den Firmendaten fehlt (BR-DE-5).")
    if not seller.get("phone"):
        problems.append("Telefonnummer in den Firmendaten fehlt (BR-DE-6).")
    if not seller.get("email"):
        problems.append("E-Mail-Adresse in den Firmendaten fehlt (BR-DE-7).")
    if not buyer.get("email"):
        problems.append("E-Mail-Adresse des Kunden fehlt (elektronische Adresse BT-49).")
    if not seller.get("iban") and not invoice.cancels_invoice_id:
        problems.append("IBAN in den Bankdaten fehlt (Zahlungsanweisungen, BR-DE-1).")
    return problems


def build_cii_xml(invoice, db_controller, profile: str = "en16931") -> bytes:
    """Returns the CII XML (validated against the XSD). profile: 'en16931' (ZUGFeRD) or 'xrechnung'."""
    if not invoice.items:
        raise ValueError("Eine E-Rechnung benötigt mindestens eine Position.")
    seller = db_controller.seller_of(invoice)
    buyer = db_controller.buyer_of(invoice)

    # A Stornorechnung is transmitted as credit note (381) with positive amounts
    is_storno = bool(invoice.cancels_invoice_id)
    sign = -1 if is_storno else 1
    reason = invoice.tax_exemption_reason or ""

    doc = Document()
    doc.context.business_parameter.id = BUSINESS_PROCESS
    doc.context.guideline_parameter.id = GUIDELINE_XRECHNUNG if profile == "xrechnung" else GUIDELINE_EN16931

    doc.header.id = invoice.invoice_number
    doc.header.type_code = "381" if is_storno else "380"
    doc.header.issue_date_time = _date(invoice.invoice_date)

    # Vehicle data as invoice note (BT-22), so it also reaches the recipient's accounting with the e-invoice
    vehicle = vehicle_text(invoice)
    if vehicle:
        note = IncludedNote()
        note.content = vehicle
        doc.header.notes.add(note)

    # Käuferreferenz (BT-10); mandatory for XRechnung, the Leitweg-ID for public authorities
    doc.trade.agreement.buyer_reference = buyer.get("buyer_reference") or (str(invoice.customer_id) if profile == "xrechnung" else None)

    # --- Seller ---
    party = doc.trade.agreement.seller
    party.name = seller.get("company_name") or f"{seller.get('first_name', '')} {seller.get('last_name', '')}".strip()
    party.address.line_one = seller.get("address")
    party.address.postcode = seller.get("postal_code")
    party.address.city_name = seller.get("city")
    party.address.country_id = "DE"
    contact_name = f"{seller.get('first_name', '')} {seller.get('last_name', '')}".strip()
    if contact_name:
        party.contact.person_name = contact_name
    if seller.get("phone"):
        party.contact.telephone.number = seller["phone"]
    if seller.get("email"):
        party.contact.email.address = seller["email"]
        party.electronic_address.uri_ID = ("EM", seller["email"])
    if seller.get("vat_id"):
        reg = TaxRegistration()
        reg.id = ("VA", seller["vat_id"])
        party.tax_registrations.add(reg)
    if seller.get("tax_id"):
        reg = TaxRegistration()
        reg.id = ("FC", seller["tax_id"])
        party.tax_registrations.add(reg)
        if not seller.get("vat_id"):
            # BR-CO-26: the buyer must be able to identify the seller by BT-29, BT-30 or BT-31; the Steuernummer
            # (BT-32) does not count. Without a USt-IdNr. (typical for small businesses) it serves as the
            # seller identifier (BT-29).
            party.id = seller["tax_id"]

    # --- Buyer ---
    party = doc.trade.agreement.buyer
    party.name = buyer.get("name")
    party.address.line_one = buyer.get("address")
    party.address.postcode = buyer.get("postal_code")
    party.address.city_name = buyer.get("city")
    party.address.country_id = country_code(buyer.get("country"))
    if buyer.get("email"):
        party.electronic_address.uri_ID = ("EM", buyer["email"])
    if buyer.get("vat_id"):
        reg = TaxRegistration()
        reg.id = ("VA", buyer["vat_id"])
        party.tax_registrations.add(reg)

    # --- Date (BT-72) or period (BG-14) of delivery ---
    if invoice.delivery_end_date:
        doc.trade.settlement.period.start = _date(invoice.delivery_date)
        doc.trade.settlement.period.end = _date(invoice.delivery_end_date)
    else:
        doc.trade.delivery.event.occurrence = _date(invoice.delivery_date)
    # Intra-community supply: the country the goods were delivered to is mandatory (BR-IC-12);
    # the delivery address is the buyer's address
    if any(vat_category(i.tax_percent, reason) == "K" for i in invoice.items):
        ship_to = doc.trade.delivery.ship_to
        ship_to.name = buyer.get("name")
        ship_to.address.line_one = buyer.get("address")
        ship_to.address.postcode = buyer.get("postal_code")
        ship_to.address.city_name = buyer.get("city")
        ship_to.address.country_id = country_code(buyer.get("country"))

    # --- Settlement ---
    settlement = doc.trade.settlement
    settlement.currency_code = "EUR"
    if is_storno:
        original = db_controller.get_invoice_header(invoice.cancels_invoice_id)
        if original:
            settlement.invoice_referenced_document.issuer_assigned_id = original.invoice_number
            settlement.invoice_referenced_document.issue_date_time = _date(original.invoice_date)

    iban = (seller.get("iban") or "").replace(" ", "")
    if iban and not is_storno:
        means = PaymentMeans()
        means.type_code = "58" # SEPA credit transfer
        means.payee_account.iban = iban
        if seller.get("account_holder"):
            means.payee_account.account_name = seller["account_holder"]
        bic = (seller.get("bic") or "").replace(" ", "")
        if bic:
            means.payee_institution.bic = bic
        settlement.payment_means.add(means)
    elif is_storno:
        # XRechnung requires payment instructions on every invoice (BR-DE-1); the amount of a
        # cancellation is settled against the original invoice, not paid to the seller's account
        means = PaymentMeans()
        means.type_code = "1" # instrument not defined
        means.information.add("Verrechnung mit der stornierten Rechnung bzw. Erstattung")
        settlement.payment_means.add(means)

    if not is_storno:
        payment_days = db_controller.payment_terms_of(invoice)
        terms = PaymentTerms()
        terms.description = f"Zahlbar {payment_terms_text(payment_days)} ohne Abzug."
        terms.due = _date(invoice.invoice_date + timedelta(days=payment_days))
        settlement.terms.add(terms)

    credit = abs(invoice.credit_amount or 0.0)
    items = invoice.items
    positive_items = [{"total_price": abs(i.total_price), "tax_percent": i.tax_percent} for i in items]
    breakdown = tax_breakdown(positive_items, credit)

    # One tax group per rate (BG-23)
    for rate, (basis, tax_amount) in sorted(breakdown.items()):
        tax = ApplicableTradeTax()
        tax.calculated_amount = _dec(tax_amount)
        tax.basis_amount = _dec(basis)
        category = vat_category(rate, reason)
        tax.type_code = "VAT"
        tax.category_code = category
        tax.rate_applicable_percent = Decimal(str(rate))
        if category != "S": # BR-S-10: no exemption reason for the standard rate
            tax.exemption_reason = reason or "Steuerbefreit"
        settlement.trade_tax.add(tax)

    # The credit (Gutschrift) is a document level allowance, split over the tax rates
    if credit:
        nets = tax_breakdown(positive_items)
        for rate in sorted(breakdown):
            share = round_money(nets[rate][0] - breakdown[rate][0])
            if not share:
                continue
            allowance = TradeAllowanceCharge()
            allowance.indicator = False
            allowance.actual_amount = _dec(share)
            allowance.reason = invoice.credit_desc or "Gutschrift"
            category = CategoryTradeTax()
            category.type_code = "VAT"
            category.category_code = vat_category(rate, reason)
            category.rate_applicable_percent = Decimal(str(rate))
            allowance.trade_tax.add(category)
            settlement.allowance_charge.add(allowance)

    summation = settlement.monetary_summation
    summation.line_total = _dec(sign * invoice.net_amount)
    summation.charge_total = Decimal("0.00")
    summation.allowance_total = _dec(credit)
    # Only the VAT total carries the currency, the other amounts must not (CII-DT-031)
    summation.tax_basis_total = (_dec(sign * invoice.net_amount - credit), None)
    summation.tax_total = (_dec(sign * invoice.tax_amount), "EUR")
    summation.grand_total = (_dec(sign * invoice.gross_amount), None)
    summation.due_amount = _dec(sign * invoice.gross_amount)

    # --- Items ---
    for i, item in enumerate(items, 1):
        line = LineItem()
        line.document.line_id = str(i)
        line.product.name = item.title
        if item.description:
            line.product.description = item.description

        unit_price = Decimal(str(round(abs(item.unit_price), 4)))
        net_price = Decimal(str(round(float(unit_price) * (100 - (item.discount_percent or 0.0)) / 100, 4)))
        line.agreement.gross.amount = unit_price
        line.agreement.net.amount = net_price
        if net_price != unit_price:
            # The discount must be stated with the gross price: net price = gross price - allowance (PEPPOL-EN16931-R046)
            discount = AllowanceCharge()
            discount.indicator = False
            discount.actual_amount = unit_price - net_price
            line.agreement.gross.charge.add(discount)

        line.delivery.billed_quantity = (Decimal(str(item.quantity)), UNIT_CODES.get((item.unit or "").strip().lower(), "C62"))

        line.settlement.trade_tax.type_code = "VAT"
        line.settlement.trade_tax.category_code = vat_category(item.tax_percent, reason)
        line.settlement.trade_tax.rate_applicable_percent = Decimal(str(item.tax_percent))
        line.settlement.monetary_summation.total_amount = _dec(abs(item.total_price))

        doc.trade.items.add(line)

    # Validates against the Factur-X EN 16931 XSD (same CII D16B schema as XRechnung CII)
    try:
        return doc.serialize(schema="FACTUR-X_EN16931")
    except Exception as e:
        # The schema errors are English and technical: logged, the user gets a German message
        logging.getLogger(__name__).exception("E-Rechnung verletzt das XML-Schema: %s", e)
        raise ValueError("Die E-Rechnung entspricht nicht dem vorgeschriebenen XML-Schema (technischer Fehler). "
                         "Bitte melden Sie diesen Fehler.") from e

