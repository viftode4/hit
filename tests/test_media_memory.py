import unittest
from unittest.mock import patch

from hit import media_memory, store


class MediaMemoryTest(unittest.TestCase):
    def test_recovered_host_allows_jobs_even_with_large_old_swap_file(self):
        snapshot = {"pressure": "normal", "available_percent": 73, "swap_used": "28672M"}
        with (patch.object(media_memory, "_snapshot", return_value=snapshot),
              patch.object(media_memory, "_swapout_bytes") as swap,
              patch.object(media_memory, "_largest_processes") as processes):
            media_memory.preflight("LTX")
        swap.assert_not_called()
        processes.assert_not_called()

    def test_tight_memory_without_active_swapping_allows_job(self):
        snapshot = {"pressure": "normal", "available_percent": 18, "swap_used": "22000M"}
        with (patch.object(media_memory, "_snapshot", return_value=snapshot),
              patch.object(media_memory, "_swapout_bytes", side_effect=[16_000_000, 16_000_000]),
              patch.object(media_memory.time, "monotonic", side_effect=[10.0, 10.25]),
              patch.object(media_memory.time, "sleep")):
            media_memory.preflight("Qwen")

    def test_pressure_and_active_swap_refusals_report_real_process_data(self):
        owner = {"name": "ComfyUI", "rss_bytes": 42 * 1024**3, "pid": 512}
        for pressure, available in (("warning", 35), ("normal", 18), ("normal", 7)):
            with self.subTest(pressure=pressure, available=available):
                snapshot = {"pressure": pressure, "available_percent": available, "swap_used": "22000M"}
                with (patch.object(media_memory, "_snapshot", return_value=snapshot),
                      patch.object(media_memory, "_swapout_bytes", side_effect=[0, 99_000_000]),
                      patch.object(media_memory, "_largest_processes", return_value=[owner]),
                      patch.object(media_memory.time, "monotonic", side_effect=[10.0, 10.25]),
                      patch.object(media_memory.time, "sleep"),
                      self.assertRaises(store.HitError) as raised):
                    media_memory.preflight("LTX video generation")
                error = raised.exception
                self.assertEqual(error.code, "media_memory_pressure")
                self.assertIn("ComfyUI (PID 512, 42.0 GiB RSS)", error.message)
                self.assertEqual(error.details["largest_processes"], [owner])
                self.assertEqual("recent_swapout_bytes_per_second" in error.details, available == 18)

    def test_macos_processes_are_ranked_by_footprint_when_rss_understates_it(self):
        gib = 1024**3
        sample = {123: {"physical_footprint_bytes": 7 * gib}, 456: {"physical_footprint_bytes": 24 * gib}}
        with (patch.object(media_memory, "_query", side_effect=["123 7000000 other\n456 3000000 python", "ltx-2-mlx", "other"]),
              patch.object(media_memory, "process_footprint", side_effect=sample.get)):
            owners = media_memory._largest_processes()
        self.assertEqual([item["pid"] for item in owners], [456, 123])
        self.assertEqual(owners[0]["name"], "LTX MLX")
        snapshot = {"pressure": "warning", "available_percent": 42, "swap_used": "3481M"}
        with (patch.object(media_memory, "_snapshot", return_value=snapshot),
              patch.object(media_memory, "_largest_processes", return_value=owners),
              self.assertRaisesRegex(store.HitError, "24.0 GiB physical footprint, 2.9 GiB RSS")):
            media_memory.preflight("Qwen")
