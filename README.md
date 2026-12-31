# TimerCam KVM 검증

GitHub Actions의 Ubuntu 호스트에서 KVM으로 Android 15 에뮬레이터를 실행합니다. 앱과 계측 APK는 TimerCam 0.1.2 검증용입니다. 워크플로는 수동 실행으로 시작하며 최대 15분 동안 동작합니다.

워크플로는 Android의 VirtIO 마이크가 열렸다는 계측 신호를 받을 때마다 로컬 gRPC 가상 마이크를 연결합니다. 호스트 PulseAudio 전달 중 게스트 ALSA 읽기가 반복해서 시간 초과된 기록을 토대로 테스트 입력을 이 경로로 연결했습니다. 997 Hz 입력은 순서대로 전달하고, 초기 200 ms 분량을 미리 공급합니다. Android의 인코딩 전 `AudioRecord` WAV, 기본 `MediaRecorder` 녹화와 화면을 켠 TimerCam 녹화를 진단 자료로 수집합니다.

앱의 실제 버튼을 눌러 90초 녹화를 시작하고 즉시 잠급니다. 화면이 꺼진 동안 자동 저장된 MP4의 길이, 영상 프레임 간격, 화면 멈춤, 재생 가능 여부, 음성 구간을 검사합니다. 최대 프레임 간격은 250 ms 미만, 테스트음이 검출되지 않는 연속 구간은 200 ms 이하를 통과 기준으로 사용합니다. 실행 로그, PCM과 검증용 MP4는 `timercam-kvm-evidence`에 남습니다.

별도의 로컬 PulseAudio 비교에는 `qa/write_pulse_tone.py`를 사용합니다. 이 도구는 전용 FIFO로 10 ms씩 테스트음을 공급합니다.
