# soc_ekf: one C source tree, two targets.
#   make test   laptop: build with gcc, unit checks, C (float32) vs Python (float64) on the test vectors (P6)
#   make arm    Cortex-M4F build (built-only): flash/RAM size, check that no software-double routines are linked
#   make model  regenerate the model tables in src/ and include/ from model/ecm_25C.json

PY      ?= ../.venv/bin/python
CC      ?= gcc
BUILD   := ../build
SRC     := src/soc_ekf.c src/soc_ekf_model_25C.c
HDR     := include/soc_ekf.h include/soc_ekf_model_25C.h
WARN    := -std=c99 -Wall -Wextra -Wpedantic -Wshadow -Wdouble-promotion -Wfloat-conversion -Werror
CFLAGS  := $(WARN) -O2 -Iinclude

ARMCC   := arm-none-eabi-gcc
ARMCPU  := -mcpu=cortex-m4 -mthumb -mfpu=fpv4-sp-d16 -mfloat-abi=hard
ARMFLAGS:= $(WARN) $(ARMCPU) -O2 -ffunction-sections -fdata-sections -Iinclude

.PHONY: test unit host model arm clean

host: $(BUILD)/host/soc_ekf_test

$(BUILD)/host/soc_ekf_test: $(SRC) $(HDR) test/test_main.c
	mkdir -p $(@D)
	$(CC) $(CFLAGS) $(SRC) test/test_main.c -lm -o $@

unit: host
	$(BUILD)/host/soc_ekf_test --unit

model:
	$(PY) ../sim/export_c.py

test: model unit
	$(PY) ../test/check_c_vs_python.py $(BUILD)/host/soc_ekf_test

arm: $(SRC) $(HDR) test/arm_main.c
	mkdir -p $(BUILD)/arm
	$(ARMCC) $(ARMFLAGS) --specs=nano.specs --specs=nosys.specs -Wl,--gc-sections \
	    -Wl,-Map=$(BUILD)/arm/soc_ekf_arm.map $(SRC) test/arm_main.c -lm -o $(BUILD)/arm/soc_ekf_arm.elf
	arm-none-eabi-size $(BUILD)/arm/soc_ekf_arm.elf
	@echo "estimator code + tables (bytes):"
	@arm-none-eabi-nm --size-sort -S --radix=d $(BUILD)/arm/soc_ekf_arm.elf | grep -E ' soc_ekf|SOC_EKF_|ocv_segment' | awk '{t+=$$2; print "  " $$2+0 "\t" $$4} END {print "  total " t}'
	@echo "libm float routines linked:"
	@arm-none-eabi-nm $(BUILD)/arm/soc_ekf_arm.elf | grep -E ' (expf|asinhf|sqrtf|floorf|logf|log1pf|__ieee754_\w+f)$$' | awk '{print "  " $$3}'
	@if arm-none-eabi-nm $(BUILD)/arm/soc_ekf_arm.elf | grep -qE '__aeabi_d|__adddf3|__muldf3|__divdf3'; then \
	    echo "FAIL: software double-precision routines linked"; exit 1; \
	else echo "OK: no software double-precision routines linked"; fi

clean:
	rm -rf $(BUILD)/host $(BUILD)/arm
