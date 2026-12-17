"""Trusted inference implementations; model identities belong to YAML files."""

DETECTOR_ADAPTERS: dict[str, tuple[str, str]] = {
    "transformers_grounding_dino": ("transformers", "_groundingdino_runner"),
    "transformers_owlv2": ("transformers", "_owlv2_runner"),
    "ultralytics_world": ("ultralytics", "_yoloworld_runner"),
    "hf_ultralytics_segmentation": ("ultralytics", "_hf_ultralytics_segmentation_runner"),
    "hf_ultralytics_detection": ("ultralytics", "_hf_ultralytics_detection_runner"),
    "hf_torchvision_deeplab": ("torchvision", "_hf_torchvision_deeplab_runner"),
    "transformers_omdet": ("transformers", "_omdet_runner"),
}
SEGMENTER_ADAPTERS: frozenset[str] = frozenset({"ultralytics_sam"})
