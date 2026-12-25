FROM ubuntu:24.04

ENV DEBIAN_FRONTEND=noninteractive
ENV VK_ICD_FILENAMES=/usr/share/vulkan/icd.d/lvp_icd.json
ENV WINEARCH=win32
ENV WINEDEBUG=-all

RUN dpkg --add-architecture i386 \
 && apt-get update \
 && apt-get install -y --no-install-recommends \
      ca-certificates curl xz-utils unzip \
      wine wine32:i386 wine64 \
      xvfb xdotool x11-utils imagemagick ffmpeg \
      mesa-vulkan-drivers mesa-vulkan-drivers:i386 \
      libvulkan1 libvulkan1:i386 vulkan-tools \
      python3 python3-pil fonts-dejavu-core \
 && rm -rf /var/lib/apt/lists/*
