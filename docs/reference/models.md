# Model assets

Binaries are not committed. `scripts/fetch_models.py` downloads the open models
used by each backend:

| Asset | Backend | Source |
| --- | --- | --- |
| `ssdlite_mobiledet_coco_qat_postprocess_edgetpu.tflite` | `edgetpu` | Google Coral test data, Apache-2.0 |
| `yolov5n.onnx` | `cpu`, Core ML, `openvino` | Ultralytics YOLOv5 v7.0, AGPL-3.0 |
| `yolov5s_relu.onnx` | RKNN conversion | Rockchip model zoo |
| anchors, labels and calibration subset | RKNN conversion | `airockchip/rknn_model_zoo` v2.3.2 |

`yolov5n.onnx` is also accepted by the CPU backend with the Rockchip and
anchor-free YOLOv8/v9 layouts; the input size is read from the model. The
OpenVINO backend also accepts an OpenVINO IR `.xml` with its `.bin`.

## RKNN

`yolov5s_relu.rknn` is built on x86 with `rknn-toolkit2`:

```sh
python3 scripts/fetch_models.py --convert
```

`install.sh` resolves a prebuilt model from `--rknn`, a local `models-rknn/`
checkout, the conversion directory or a download from `--rknn-url`,
`DIYPORT_RKNN_URL` or the default URL. The default source is
[`hutchx86/pi-port-models`](https://github.com/hutchx86/pi-port-models) tag
`v1`. A digest is checked for the default URL and when `--rknn-sha256` is set.

## Licenses

The YOLOv5 models derive from Ultralytics YOLOv5 (AGPL-3.0) through Rockchip's
model zoo (Apache-2.0). A redistributed `.rknn` is therefore AGPL-3.0. MobileDet
and the COCO label list are Apache-2.0 from Google Coral. Include the relevant
licence and attribution when redistributing.
