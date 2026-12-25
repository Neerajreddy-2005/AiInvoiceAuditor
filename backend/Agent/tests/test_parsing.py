"""Reading invoice text into fields: merged OCR columns, any column order, and blanks instead of guesses.

Run inside the agent image, from the repository root:
  docker run --rm --network none -v "$PWD/backend/Agent/tests:/app/tests:ro" \
    aiinvoiceauditor/agent:1.0 python -m unittest tests.test_parsing -v
"""
import time
import unittest

from app.parsing import parse_invoice


def fields(text):
    return parse_invoice(text)["fields"]


def rows(text):
    return [(i["description"], i["quantity"], i["unit_price"], i["line_total"]) for i in parse_invoice(text)["line_items"]]


class MergedColumns(unittest.TestCase):
    def test_labels_in_the_middle_of_a_line_are_read(self):
        got = fields("Oakline Supplies INVOICE ID INV/24-30/608\nBuyer: Ana Ruiz Invoice Date: 26-Feb-2020 Due Date: 26-Mar-2020\n"
                     "Branch North SUB_TOTAL : 100.00 USD\nThank you! TAX:VAT (5.5%): 5.50 USD\nNotes TOTAL : 105.50 USD")
        self.assertEqual(got, {"invoice_number": "INV/24-30/608", "invoice_date": "2020-02-26", "vendor_name": "Oakline Supplies",
                               "po_number": None, "currency": "USD", "subtotal_amount": "100.00", "tax_rate_pct": "5.5",
                               "tax_amount": "5.50", "total_amount": "105.50"})

    def test_a_different_date_number_or_total_is_not_taken(self):
        got = fields("Oakline Supplies\nNorth depot Delivery Date: 01-Feb-2020\nSee Original Invoice No: INV-9\nAll Line Total: 5.00")
        self.assertEqual((got["invoice_date"], got["invoice_number"], got["total_amount"]), (None, None, None))

    def test_the_amount_left_to_pay_does_not_replace_the_total(self):
        self.assertEqual(fields("TOTAL: 500.00 USD\nBALANCE DUE: 100.00 USD")["total_amount"], "500.00")
        self.assertEqual(fields("BALANCE DUE: 100.00 USD")["total_amount"], "100.00")

    def test_a_german_title_gives_the_number_and_the_date(self):
        got = fields("Handelsrechnung (380) Nr. 471102 vom 05.03.2018\nVerkäufer:\nNummer: 549910\nLieferant GmbH\n"
                     "Rechnungssumme ohne USt. 100,00\nSteuerbetrag in EUR 19,00\nBruttosumme 119,00\nZahlbetrag 19,00")
        self.assertEqual((got["invoice_number"], got["invoice_date"], got["vendor_name"], got["subtotal_amount"],
                          got["tax_amount"], got["total_amount"]),
                         ("471102", "2018-03-05", "Lieferant GmbH", "100.00", "19.00", "119.00"))


    def test_spanish_and_german_labels_in_the_middle_of_a_line_are_read(self):
        spanish = fields("Cliente: Factura\nAcme Factura No: PM-0418\nCalle 4 Fecha: 21 de septiembre de 2026\nLeeds Fecha de vencimiento: 1 de enero de 2027")
        self.assertEqual((spanish["invoice_number"], spanish["invoice_date"]), ("PM-0418", "2026-09-21"))
        german = fields("Acme Rechnungsnummer: BW-20931\nWeg 4 Rechnungsdatum: 28.09.2026\nLeeds Bestellnummer: PO-2404")
        self.assertEqual((german["invoice_number"], german["invoice_date"], german["po_number"]), ("BW-20931", "2026-09-28", "PO-2404"))

    def test_other_common_english_labels_are_read(self):
        got = fields("Oakline Supplies Ltd Sales Invoice\nInvoice No: A-17\nIssue Date: 02-Mar-2026\nCustomer PO: 45106143\n"
                     "Amount before tax: 100.00\nSales Tax (20%) 20.00\nTotal Payable GBP 120.00")
        self.assertEqual(got, {"vendor_name": "Oakline Supplies Ltd", "invoice_number": "A-17", "invoice_date": "2026-03-02",
                               "po_number": "45106143", "subtotal_amount": "100.00", "tax_rate_pct": "20", "tax_amount": "20.00",
                               "total_amount": "120.00", "currency": "GBP"})
        self.assertEqual(fields("Your Order No.: PO-108192")["po_number"], "PO-108192")

    def test_values_printed_under_their_labels_are_read_only_when_each_one_fits(self):
        got = fields("Invoice # Invoice Date Purchase Order\nA-17 02 Mar 2026 PO100233")
        self.assertEqual((got["invoice_number"], got["invoice_date"], got["po_number"]), ("A-17", "2026-03-02", "PO100233"))
        due = fields("Invoice No Due Date Invoice Date\nA-17 01-Apr-2026 02-Mar-2026")
        self.assertEqual((due["invoice_number"], due["invoice_date"]), ("A-17", "2026-03-02"))
        for below in ("02-Mar-2026 A-17", "A-17", "Oakline Supplies Ltd"):  # another order, a value missing, another line
            got = fields("Invoice # Invoice Date\n" + below)
            self.assertEqual((got["invoice_number"], got["invoice_date"]), (None, None))


class VendorName(unittest.TestCase):
    def test_a_title_a_buyer_or_a_sentence_is_never_the_vendor(self):
        self.assertEqual(fields("TAX INVOICE\nOakline Supplies\nBill to: Ana Ruiz")["vendor_name"], "Oakline Supplies")
        self.assertIsNone(fields("COMMERCIAL INVOICE\nBILL_TO:\nAna Ruiz\n12 Long Road\nLeeds")["vendor_name"])
        self.assertIsNone(fields("INVOICE\nThis order is shipped through our courier")["vendor_name"])

    def test_a_seller_label_wins_over_the_first_line(self):
        self.assertEqual(fields("Sample Document\nSeller: Oakline Supplies\nBuyer: Ana Ruiz")["vendor_name"], "Oakline Supplies")


class TableRows(unittest.TestCase):
    def test_numbers_follow_the_order_of_the_heading(self):
        want = [("Steel hooks", "6.00", "0.54", "3.24")]
        self.assertEqual(rows("Item Price Quantity Amount\nSteel hooks 0.54 6.00 3.24"), want)
        self.assertEqual(rows("ltem Price Quantity Amount\nSteel hooks 0.54 6.00 3.24"), want)  # "Item" misread by OCR
        self.assertEqual(rows("Qty ID Description Unit price Amount\n6.00 468538 Steel hooks 0.54 3.24"), want)
        self.assertEqual(rows("ITEMS QUANTITY PRICE TAX AMOUNT\nSteel hooks 6.00 $0.54 $0.00 $3.24"), want)

    def test_wrong_arithmetic_is_kept_as_printed_so_the_checks_can_flag_it(self):
        self.assertEqual(rows("Description Qty Price Total\nSteel hooks 6 2.00 99.00"), [("Steel hooks", "6", "2.00", "99.00")])

    def test_a_table_without_a_readable_heading_needs_matching_arithmetic(self):
        self.assertEqual(rows("Steel hooks. $0.54 6.00 $3.24"), [("Steel hooks", "6.00", "0.54", "3.24")])
        self.assertEqual(rows("Steel hooks. $0.54 6.00 $9.99"), [])
        self.assertEqual(rows("Steel hooks 2 3 6"), [])  # quantity and price can't be told apart

    def test_a_tax_rate_is_never_read_as_a_quantity(self):
        text = "Pos Beschreibung Nettopreis Menge USt.\n1 Miettage 86,5500 2 Stk 19 % 173,10"
        self.assertEqual(rows(text), [("Miettage", "2", "86.5500", "173.10")])
        self.assertEqual(rows("Description Qty Price Total\nSteel hooks 6 19% 12.00"), [])

    def test_a_currency_sign_after_a_space_and_commas_in_the_text_are_kept(self):
        self.assertEqual(rows("Artikel-Nr Beschreibung Menge Einzelpreis Gesamt\nWZG-4 Bohrer, 18 V 8 164,90 € 1.319,20 €"),
                         [("Bohrer, 18 V", "8", "164.90", "1319.20")])
        self.assertEqual(rows("Description Qty Price Total\nPaper, A4 2 € 3.00 € 6.00"), [("Paper, A4", "2", "3.00", "6.00")])

    def test_a_currency_code_beside_each_amount_is_not_part_of_the_row(self):
        want = [("Steel hooks", "6", "1250.00", "7500.00")]
        self.assertEqual(rows("Part No. Details Price each QTY Net Amount\nWZ-4 Steel hooks USD 1,250.00 6 USD 7,500.00"), want)
        self.assertEqual(rows("Quantity SKU Product Price each Line Total\n6 WZ-4 Steel hooks 1,250.00 USD 7,500.00 USD"), want)

    def test_a_thousands_comma_misread_as_a_dot_keeps_the_cents(self):
        self.assertEqual(rows("Description Qty Price Total\nSteel hooks 10 329.44 3.294.40"), [("Steel hooks", "10", "329.44", "3294.40")])
        self.assertEqual(rows("Description Qty Price Total\nSteel hooks 1 1.234.567 1.234.567"), [("Steel hooks", "1", "1234567", "1234567")])

    def test_very_long_lines_are_read_quickly(self):
        started = time.monotonic()
        parse_invoice("\n".join(["a " * 50_000, "1 " * 50_000, "Description Qty Price Total", "x 1 " * 20_000, "invoice date" * 10_000]))
        self.assertLess(time.monotonic() - started, 1.0)


if __name__ == "__main__":
    unittest.main()
