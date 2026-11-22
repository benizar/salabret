"""Trusted inference implementations; model identities belong to YAML files."""

DETECTOR_ADAPTERS: dict[str, str] = {
    "transformers_grounding_dino": "_groundingdino_runner",
    "transformers_owlv2": "_owlv2_runner",
    "ultralytics_world": "_yoloworld_runner",
    "hf_ultralytics_segmentation": "_hf_ultralytics_segmentation_runner",
    "hf_ultralytics_detection": "_hf_ultralytics_detection_runner",
    "hf_torchvision_deeplab": "_hf_torchvision_deeplab_runner",
    "transformers_omdet": "_omdet_runner",
}
SEGMENTER_ADAPTERS: frozenset[str] = frozenset({"ultralytics_sam"})
