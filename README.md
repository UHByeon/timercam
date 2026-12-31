# TimerCam KVM 검증

GitHub Actions의 Ubuntu 호스트에서 KVM으로 Android 15 에뮬레이터를 실행합니다. 앱과 계측 APK는 TimerCam 0.1.2 검증용입니다. 워크플로는 수동 실행으로 시작하며 최대 15분 동안 동작합니다.

호스트는 PulseAudio의 전용 FIFO에 997 Hz 테스트음을 10 ms 단위로 공급합니다. Android의 인코딩 전 `AudioRecord` WAV와 기본 `MediaRecorder` 녹화에서 그 음을 확인합니다. 이 입력으로 두 검사를 통과하지 못하면 Android의 VirtIO 마이크가 열렸다는 계측 신호를 받을 때마다 로컬 gRPC 가상 마이크를 연결합니다. Android에서 테스트음이 확인된 입력으로 TimerCam의 화면 켜짐과 잠금 녹화를 이어서 검증합니다.

앱의 실제 버튼을 눌러 90초 녹화를 시작하고 즉시 잠급니다. 화면이 꺼진 동안 자동 저장된 MP4의 길이, 영상 프레임 간격, 화면 멈춤, 재생 가능 여부, 음성 구간을 검사합니다. 최대 프레임 간격은 250 ms 미만, 테스트음이 검출되지 않는 연속 구간은 200 ms 이하를 통과 기준으로 사용합니다. 실행 로그, PCM과 검증용 MP4는 `timercam-kvm-evidence`에 남습니다.
