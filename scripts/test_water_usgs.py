"""Offline regression checks. Run python scripts/test_water_usgs.py."""

import json
import unittest
from unittest.mock import Mock

from water_usgs import STATS_URL, daily_means, interval_rows, pages, sequence


class WaterTests(unittest.TestCase):
    def setUp(self):
        self.value = dict(
            start_date="2020-02-01",
            end_date="2020-02-29",
            sample_count=29,
            value="100",
            approval_status="approved",
            interval_type="month",
            computation="arithmetic_mean",
        )
        self.series = dict(
            parameter_code="00060",
            parent_statistic_id="00003",
            unit_of_measure="ft^3/s",
            parent_time_series_id="a",
            values=[self.value],
        )
        self.feature = dict(
            properties=dict(
                monitoring_location_id="USGS-03335500",
                country_code="US",
                site_type_code="ST",
                data=[self.series],
            )
        )

    def rows(self):
        return list(interval_rows([self.feature], ["03335500"]))

    def test_same_mean_different_coverage(self):
        self.assertEqual(self.rows(), [("03335500", "a", 2020, 2, 100)])
        for count in (28, 30, None):
            self.value["sample_count"] = count
            self.assertFalse(self.rows())
        self.value.pop("sample_count")
        self.assertFalse(self.rows())
        self.value.update(start_date="2019-02-01", end_date="2019-02-28", sample_count=28)
        self.assertEqual(self.rows()[0][-1], 100)

    def test_filters(self):
        original = self.value.copy()
        for change in [
            dict(start_date="2020-02-02"),
            dict(end_date="2020-02-28"),
            dict(approval_status="provisional"),
            dict(value=None),
            dict(computation="maximum"),
            dict(interval_type="year"),
        ]:
            self.value.update(original)
            self.value.update(change)
            self.assertFalse(self.rows())
        self.value.update(original)
        for stat in ["00001", "00002"]:
            self.series["parent_statistic_id"] = stat
            self.assertFalse(self.rows())

    def test_sequences(self):
        for x in [0, -1443.75]:
            self.value["value"] = str(x)
            self.assertEqual(self.rows()[0][-1], x)
        self.assertEqual(sequence({"a": {1: 0}, "b": {1: 0}}, [1, 2]), (0, None))
        self.assertIsNone(sequence({"a": {1: 0}, "b": {2: 0}}, [1, 2]))
        self.assertIsNone(sequence({"a": {1: 84.168}, "b": {1: 35.468}}, [1, 2]))

    def test_daily_dates_and_identity(self):
        def day(i, sid="a"):
            return dict(
                properties=dict(
                    parameter_code="00060",
                    statistic_id="00003",
                    approval_status="Approved",
                    monitoring_location_id="USGS-03335500",
                    time_series_id=sid,
                    time=f"2020-02-{i:02}",
                    unit_of_measure="ft^3/s",
                    value="100",
                )
            )

        records = [day(i) for i in range(1, 29)]
        self.assertFalse(daily_means(records + [day(28), day(29, "b")], 2020, 2))
        self.assertEqual(daily_means(records + [day(29)], 2020, 2), {("03335500", "a"): 100})

    def test_pagination(self):
        def response(next_token):
            return (
                json.dumps(
                    dict(type="FeatureCollection", features=[self.feature], next=next_token)
                ).encode(),
                {},
            )

        fetch = Mock(side_effect=[response("abc"), response(None)])
        requests = []
        self.assertEqual(len(list(pages(fetch, STATS_URL, {}, None, "monthly", requests))), 2)
        self.assertIn("next_token=abc", fetch.call_args.args[0])
        self.assertEqual(len(requests), 2)


if __name__ == "__main__":
    unittest.main()
