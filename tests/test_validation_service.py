"""The e-invoice checks in their own process give the same results as in the program process, with a way back."""
import pytest
from einvoice_cases import CASES
from src.utils import einvoice_validation as validation, validation_service
from src.utils.zugferd_generator import build_cii_xml


@pytest.fixture
def service():
    validation_service.stop()
    started = validation_service.start()
    assert started is not None
    yield started
    validation_service.stop()


def test_the_service_process_checks_like_the_program(controller, seller, service, monkeypatch):
    c = controller
    xml = build_cii_xml(c.get_invoice(CASES["Behoerde_Leitweg-ID"](c)), c, "xrechnung")
    broken = xml.replace(b"<ram:BuyerReference>04011000-12345-34</ram:BuyerReference>", b"")
    # In the service process, not here
    here = []
    original = validation.run_schematron_here
    monkeypatch.setattr(validation, "run_schematron_here", lambda *a: here.append(a) or original(*a))
    assert validation.validate_xrechnung(xml) == []
    problems = validation.validate_xrechnung(broken)
    assert any("BR-DE-15" in p for p in problems)
    assert here == []
    monkeypatch.undo()
    assert problems == validation.run_schematron_here(validation._CEN_XSLT, broken) + \
        validation.run_schematron_here(validation._XRECHNUNG_XSLT, broken)


def test_a_check_error_is_reported_like_before(service):
    # Not XML at all: the service reports the error, the program process repeats the check and raises Saxon's
    # error as before; the service keeps running
    from saxonche import PySaxonApiError
    with pytest.raises(PySaxonApiError):
        validation.validate_en16931(b"kein xml")
    assert validation_service._service is service


def test_without_the_service_the_program_checks_itself(controller, seller, service):
    c = controller
    xml = build_cii_xml(c.get_invoice(CASES["Behoerde_Leitweg-ID"](c)), c, "en16931")
    service._process.kill()
    service._process.join(5)
    assert validation.validate_en16931(xml) == []  # checked here
    assert validation_service._service is None
