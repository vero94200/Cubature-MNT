import unittest

import numpy as np
import pandas as pd

from src.cubature import calculate_cubature_grid, compute_difference_grid


def rectangle(x_min, y_min, x_max, y_max, altitude):
    """Quatre coins d'un rectangle plan, dans le sens antihoraire."""
    return pd.DataFrame(
        {
            "Est": [x_min, x_max, x_max, x_min],
            "Nord": [y_min, y_min, y_max, y_max],
            "Altitude": [altitude] * 4,
        }
    )


class CubatureGridTest(unittest.TestCase):
    def test_centres_et_valeurs_restent_dans_emprise_non_multiple(self):
        tn = rectangle(0.0, 0.0, 2.1, 1.3, 2.0)
        projet = rectangle(0.0, 0.0, 2.1, 1.3, 1.0)

        xi, yi, diff = compute_difference_grid(tn, projet, resolution=1.0)

        self.assertGreaterEqual(float(xi.min()), 0.0)
        self.assertLessEqual(float(xi.max()), 2.1)
        self.assertGreaterEqual(float(yi.min()), 0.0)
        self.assertLessEqual(float(yi.max()), 1.3)
        self.assertFalse(np.isnan(diff).any())

    def test_volume_deblai_constant_sur_emprise_non_multiple(self):
        tn = rectangle(0.0, 0.0, 2.5, 1.5, 2.0)
        projet = rectangle(0.0, 0.0, 2.5, 1.5, 1.0)

        deblais, remblais = calculate_cubature_grid(tn, projet, resolution=1.0)

        self.assertAlmostEqual(deblais, 2.5 * 1.5 * 1.0, places=6)
        self.assertAlmostEqual(remblais, 0.0, places=6)

    def test_volume_constant_negatif_sur_emprise_non_multiple(self):
        tn = rectangle(0.0, 0.0, 2.5, 1.5, 1.0)
        projet = rectangle(0.0, 0.0, 2.5, 1.5, 3.0)

        deblais, remblais = calculate_cubature_grid(tn, projet, resolution=1.0)

        self.assertAlmostEqual(deblais, 0.0, places=6)
        self.assertAlmostEqual(remblais, 2.5 * 1.5 * 2.0, places=6)

    def test_recouvrement_partiel_utilise_seulement_emprise_commune(self):
        tn = rectangle(0.0, 0.0, 3.0, 2.0, 2.0)
        projet = rectangle(1.0, 0.5, 2.5, 1.5, 1.0)

        deblais, remblais = calculate_cubature_grid(tn, projet, resolution=1.0)

        self.assertAlmostEqual(deblais, 1.5 * 1.0, places=6)
        self.assertAlmostEqual(remblais, 0.0, places=6)

    def test_resolution_divisant_exactement_emprise_inchangee(self):
        tn = rectangle(0.0, 0.0, 2.0, 2.0, 2.0)
        projet = rectangle(0.0, 0.0, 2.0, 2.0, 1.0)

        xi, yi, diff = compute_difference_grid(tn, projet, resolution=1.0)
        deblais, remblais = calculate_cubature_grid(tn, projet, resolution=1.0)

        np.testing.assert_allclose(xi, [0.5, 1.5])
        np.testing.assert_allclose(yi, [0.5, 1.5])
        self.assertEqual(diff.shape, (2, 2))
        self.assertAlmostEqual(deblais, 4.0, places=6)
        self.assertAlmostEqual(remblais, 0.0, places=6)


if __name__ == "__main__":
    unittest.main()
