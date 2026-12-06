import unittest

import numpy as np

from scripts.train_models import evaluate, tune_thresholds


class TrainModelTests(unittest.TestCase):
    def test_thresholds_are_selected_per_label_from_validation(self) -> None:
        truth = np.array([[1, 0], [1, 1], [0, 1], [0, 0]])
        probabilities = np.array(
            [[0.45, 0.6], [0.35, 0.8], [0.25, 0.9], [0.1, 0.1]]
        )

        thresholds = tune_thresholds(
            truth,
            probabilities,
            candidates=np.array([0.3, 0.5, 0.7]),
        )

        np.testing.assert_array_equal(thresholds, np.array([0.3, 0.7]))

    def test_metrics_include_per_label_confusion_counts(self) -> None:
        truth = np.array([[1, 0], [0, 1], [1, 1]])
        probabilities = np.array([[0.8, 0.2], [0.4, 0.7], [0.6, 0.9]])

        result = evaluate(truth, probabilities, np.array([0.5, 0.5]), ["A", "B"])

        self.assertEqual(result["subset_accuracy"], 1.0)
        self.assertEqual(result["per_label"]["A"]["confusion_matrix"]["tp"], 2)
        self.assertEqual(result["per_label"]["B"]["confusion_matrix"]["tp"], 2)
        self.assertEqual(result["per_label"]["A"]["roc_auc"], 1.0)
        self.assertEqual(result["macro_roc_auc"], 1.0)
        self.assertEqual(result["micro_roc_auc"], 1.0)

    def test_threshold_tuning_rejects_mismatched_matrices(self) -> None:
        with self.assertRaisesRegex(ValueError, "same two-dimensional shape"):
            tune_thresholds(np.zeros((2, 1)), np.zeros((2, 2)))


if __name__ == "__main__":
    unittest.main()
