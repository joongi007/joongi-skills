# 로봇과 센서 도구

| 작업 | 도구와 산출물 |
|---|---|
| 로봇 하드웨어·PCB | [FreeCAD](https://www.freecad.org/), [SOLIDWORKS](https://help.solidworks.com/2025/english/SolidWorks/sldworks/c_step_files.htm) 등 팀의 기구 CAD에서 원본 형상·STEP을 검토한다. PCB의 규칙은 프로젝트가 쓰는 [KiCad CLI](https://docs.kicad.org/9.0/en/cli/cli.html)나 [Altium Designer](https://www.altium.com/documentation/altium-designer/pcb/drc/setting-up-running)에서 검사하고, 규칙 집합과 보고서를 남긴다. |
| 로봇 알고리즘·시뮬레이션 | 모델·실험이 정의된 환경을 확인한다. 제어·동역학 연구에는 Shelf의 [MuJoCo](https://github.com/google-deepmind/mujoco), ROS 2 연동 시뮬레이션에는 [Gazebo](https://gazebosim.org/docs/latest/getstarted/), Webots 월드로 관리하는 프로젝트에는 [Webots](https://cyberbotics.com/doc/guide/index)를 쓸 수 있다. 월드·모델·시드·궤적과 결과를 기록한다. Shelf의 [LeRobot](https://github.com/huggingface/lerobot)은 데이터셋·학습·오프라인 평가 후보다. |
| 센서·임베디드 개발 | 로직 분석기 기록은 포맷에 맞는 [PulseView](https://www.sigrok.org/wiki/PulseView)나 [Saleae Logic 2](https://docs.saleae.com/automation/), 로봇 측정 기록은 [rosbag2](https://github.com/ros2/rosbag2)와 [Foxglove](https://docs.foxglove.dev/docs/visualization), 카메라 보정은 [OpenCV](https://docs.opencv.org/4.x/dc/dbb/tutorial_py_calibration.html) 등 프로젝트의 파이프라인을 사용한다. 단위·샘플링·타임스탬프·좌표계·오차를 남긴다. |

CERN은 전자 설계용 KiCad 부품 라이브러리를 공개했다. Google DeepMind 팀은 MuJoCo 기반 로봇 학습
실험과 시뮬레이션에서 실물로 정책을 옮기는 실험을 기술 보고서에 공개했다.
[CERN의 라이브러리 발표](https://home.cern/cerns-kicad-component-library-now-open-source/)
· [MuJoCo Playground 논문](https://www.roboticsproceedings.org/rss21/p020.pdf)

처음 자동화할 범위는 시뮬레이션, CAD·EDA 검사, 저장된 센서 로그 분석으로 잡는다. 기록 재생은 실물 장치가
없는 별도 환경에서 하고, 카메라·측정 데이터의 공개 범위를 확인한다. 펌웨어 배포, 모터 제어, 실물 장치에
연결하는 작업에는 현장 운영자의 승인과 독립적인 안전 제어가 필요하다. Shelf의
[Unitree RobotSkills](https://github.com/unitreerobotics/unitree_robotskills)는 실물 제어 범위가 있어
Hub의 기본 연결 후보에서 제외한다.
