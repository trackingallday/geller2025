"""The API changes the UTC inspection date from the app to the NZ date."""
import datetime
from unittest import mock

from django.test import SimpleTestCase

from .serializers import ReportSubmissionSerializer

UTC = datetime.timezone.utc


def _validate_at(moment, value):
    with mock.patch('django.utils.timezone.now', return_value=moment):
        return ReportSubmissionSerializer().validate_inspection_date(value)


class InspectionDateTests(SimpleTestCase):
    def test_nz_morning_utc_date_becomes_nz_date(self):
        # 23:04 UTC on 1 Dec is 12:04 NZDT on 2 Dec.
        moment = datetime.datetime(2026, 12, 1, 23, 4, tzinfo=UTC)
        result = _validate_at(moment, datetime.date(2026, 12, 1))
        self.assertEqual(result, datetime.date(2026, 12, 2))

    def test_nz_afternoon_date_stays(self):
        # 02:00 UTC on 2 Dec is 15:00 NZDT on 2 Dec. The two dates agree.
        moment = datetime.datetime(2026, 12, 2, 2, 0, tzinfo=UTC)
        result = _validate_at(moment, datetime.date(2026, 12, 2))
        self.assertEqual(result, datetime.date(2026, 12, 2))

    def test_date_set_by_hand_stays(self):
        moment = datetime.datetime(2026, 12, 1, 23, 4, tzinfo=UTC)
        result = _validate_at(moment, datetime.date(2026, 11, 20))
        self.assertEqual(result, datetime.date(2026, 11, 20))
