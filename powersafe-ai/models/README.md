# 本机识别模型

## MediaPipe Pose Landmarker Full

完整迁移包包含 Google MediaPipe Pose Landmarker Full 原文件。Git 克隆后，服务启动时会下载并校验该文件。

- [模型说明](https://developers.google.com/edge/mediapipe/solutions/vision/pose_landmarker#models)
- [下载 pose_landmarker_full.task](https://storage.googleapis.com/mediapipe-models/pose_landmarker/pose_landmarker_full/float16/1/pose_landmarker_full.task)
- 迁移包文件的 SHA-256 为 `4eaa5eb7a98365221087693fcc286334cf0858e2eb6e15b506aa4a7ecdcec4ad`。
- Google 下载文件的 SHA-256 为 `5134a3aad27a58b93da0088d431f366da362b44e3ccfbe3462b3827a839011b1`。两个文件内的 TFLite 模型逐字节一致，归档条目的时间戳有差异。

如果重新下载，把文件放回这个目录，文件名保持为 `pose_landmarker_full.task`。随附 MediaPipe 的 LICENSE 与 NOTICE。

## 人员与 PPE

| 本地文件名 | 用途 | SHA-256 | 来源 |
| --- | --- | --- | --- |
| `yolo11n.pt` | 人员 | `0ebbc80d4a7680d14987a577cd21342b65ecfd94632bd9a8da63ae6417644ee1` | [Ultralytics YOLO11n](https://huggingface.co/Ultralytics/YOLO11/blob/main/yolo11n.pt) |
| `yolo11n-hardhat-wesjos.pt` | 安全帽、未戴安全帽 | `93c8ddf095891486590430edd3451525355e9b76b0be73543b5aa87435ce9a6e` | [Wes Jos，原文件名 yolo11n_safety.pt](https://huggingface.co/wesjos/Yolo-hard-hat-safety-vest/blob/main/yolo11n_safety.pt) |
| `yolov8s-ppe-keremberke.pt` | 手套、裸手 | `60f614bea05e1a4494db5c3f5678d0babbbbf28037c9666f5775dbcf4ba63966` | [Keremberke PPE，原文件名 best.pt](https://huggingface.co/keremberke/yolov8s-protective-equipment-detection/blob/main/best.pt) |
| `yolov8m-gloves.pt` | 独立手套检测，取类别 1 `Gloves` 和 6 `NO-Gloves` | `2b33d4d016f9751c5a25f4a72ce050e0a7e4e140b11c1669978d7154003a4f61` | 项目提供，原文件名 `best.pt` |

在支持 PPE 的电脑上，启动脚本会下载并校验三份公开权重，已通过校验的文件会直接复用。独立手套权重没有已知的公开下载地址。请从完整迁移包复制 `powersafe-ai/models/yolov8m-gloves.pt` 到此目录。

如果目标电脑无法连接模型站点，可以把完整迁移包中的五个模型文件一并复制到此目录，再重新启动应用。
