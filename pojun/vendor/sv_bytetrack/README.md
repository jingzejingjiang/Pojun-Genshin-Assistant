# Supervision ByteTrack

This directory includes the ByteTrack module of [Supervision 0.25.1](https://pypi.org/project/supervision/0.25.1/), distributed under the accompanying MIT license.

The source wheel is supervision-0.25.1-py3-none-any.whl with SHA-256 ebc015c22983bc64563beda75f5f529e465e4020b318da07948ce03148307a72.

Only the NumPy and SciPy tensor path is bundled. Package imports are relative, the unused Detections wrapper was removed and box_iou_batch was extracted from supervision/detection/utils.py. No detector, model weights or other Supervision modules are included.
