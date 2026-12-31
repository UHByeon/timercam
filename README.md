# TimerCam KVM 검증

GitHub Actions의 Ubuntu 호스트에서 KVM으로 Android 15 에뮬레이터를 실행합니다. 앱과 계측 APK는 TimerCam 0.1.2 검증용입니다. 워크플로는 수동 실행으로 시작하며 최대 15분 동안 동작합니다.

후면 가상 카메라와 997 Hz 테스트 톤으로 Android 대조 녹화를 확인한 뒤, 앱의 실제 버튼을 눌러 90초 녹화를 시작하고 즉시 잠급니다. 화면이 꺼진 동안 자동 저장된 MP4의 길이, 영상 프레임 간격, 음성 톤과 재생 가능 여부를 확인합니다. 실행 기록과 테스트 MP4는 `timercam-kvm-evidence`에 남습니다.
