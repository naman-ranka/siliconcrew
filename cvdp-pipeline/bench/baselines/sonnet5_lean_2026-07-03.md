# CVDP agent results: sonnet5_lean_2026-07-03

**60 / 92 leak-gated PASS (65.2%)**  
raw container PASS 60, excluded by leak gate 0

## Provenance

| | |
|---|---|
| repo commit | `None` |
| image profile | osvb-2026-07 |
| image | `ghcr.io/hdl/sim/osvb@sha256:6fc999d943f1b8f8c49e7221459ae01e57afd33f7e73c3734b9a65be25e7f434` |
| image id | `None` |
| toolchain | not probed |
| dataset | `cvdp_v1.0.2_agentic_code_generation_no_commercial.jsonl` sha256 `…` (unpinned) |
| grader | `cvdp-pipeline/regrade_docker.py` (timeout Nones, network None) |
| agent / model / flow | claude / claude-sonnet-5 / auto |

Generated 2026-12-03T05:04:17+00:00

## Breakdown

| difficulty | pass / total |
|---|---|
| easy | 15 / 17 |
| hard | 9 / 20 |
| medium | 36 / 55 |

| category | pass / total |
|---|---|
| cid003 | 22 / 34 |
| cid004 | 17 / 25 |
| cid005 | 12 / 22 |
| cid016 | 9 / 11 |

Verdicts: FAIL 32, PASS 60

## Per problem

| problem | diff | cid | verdict | tests | leak | counted | log |
|---|---|---|---|---|---|---|---|
| 64b66b_codec_0001 | medium | cid005 | PASS | 0/0 | CLEAN | yes |  |
| AES_encryption_decryption_0003 | medium | cid016 | PASS | 0/0 | CLEAN | yes |  |
| AES_encryption_decryption_0005 | medium | cid016 | FAIL | 0/0 | CLEAN | no |  |
| AES_encryption_decryption_0009 | medium | cid004 | PASS | 0/0 | CLEAN | yes |  |
| AES_encryption_decryption_0012 | hard | cid004 | PASS | 0/0 | CLEAN | yes |  |
| AES_encryption_decryption_0018 | hard | cid005 | PASS | 0/0 | CLEAN | yes |  |
| DES_0001 | hard | cid003 | PASS | 0/0 | CLEAN | yes |  |
| DES_0003 | medium | cid004 | PASS | 0/0 | CLEAN | yes |  |
| DES_0005 | medium | cid005 | PASS | 0/0 | CLEAN | yes |  |
| DES_0007 | medium | cid005 | PASS | 0/0 | CLEAN | yes |  |
| Min_Hamming_Distance_Finder_0001 | medium | cid005 | PASS | 0/0 | CLEAN | yes |  |
| PCIe_endpoint_0001 | medium | cid003 | PASS | 0/0 | CLEAN | yes |  |
| arithmetic_progression_generator_0001 | easy | cid016 | FAIL | 0/0 | CLEAN | no |  |
| async_fifo_compute_ram_application_0001 | medium | cid003 | PASS | 0/0 | CLEAN | yes |  |
| async_fifo_compute_ram_application_0006 | hard | cid005 | PASS | 0/0 | CLEAN | yes |  |
| async_filo_0001 | medium | cid003 | PASS | 0/0 | CLEAN | yes |  |
| axi4lite_to_pcie_config_0003 | medium | cid004 | PASS | 0/0 | CLEAN | yes |  |
| axis_broadcaster_0001 | easy | cid016 | PASS | 0/0 | CLEAN | yes |  |
| axis_to_uart_0001 | medium | cid003 | FAIL | 0/0 | CLEAN | no |  |
| axis_to_uart_0004 | medium | cid003 | FAIL | 0/0 | CLEAN | no |  |
| barrel_shifter_0001 | easy | cid016 | PASS | 0/0 | CLEAN | yes |  |
| barrel_shifter_0002 | easy | cid004 | PASS | 0/0 | CLEAN | yes |  |
| bcd_adder_0004 | medium | cid004 | PASS | 0/0 | CLEAN | yes |  |
| binary_search_tree_algorithms_0001 | medium | cid004 | FAIL | 0/0 | CLEAN | no |  |
| binary_search_tree_algorithms_0014 | hard | cid005 | FAIL | 0/0 | CLEAN | no |  |
| binary_to_gray_0003 | easy | cid003 | PASS | 0/0 | CLEAN | yes |  |
| byte_enable_ram_0002 | medium | cid003 | PASS | 0/0 | CLEAN | yes |  |
| cache_controller_0001 | medium | cid003 | FAIL | 0/0 | CLEAN | no |  |
| caesar_cipher_0001 | easy | cid016 | PASS | 0/0 | CLEAN | yes |  |
| cellular_automata_0002 | easy | cid003 | PASS | 0/0 | CLEAN | yes |  |
| cic_decimator_0001 | easy | cid003 | PASS | 0/0 | CLEAN | yes |  |
| cipher_0001 | medium | cid003 | PASS | 0/0 | CLEAN | yes |  |
| cont_adder_0001 | medium | cid003 | PASS | 0/0 | CLEAN | yes |  |
| csr_using_apb_interface_0001 | medium | cid003 | FAIL | 0/0 | CLEAN | no |  |
| custom_fifo_0004 | medium | cid016 | PASS | 0/0 | CLEAN | yes |  |
| digital_stopwatch_0001 | easy | cid005 | FAIL | 0/0 | CLEAN | no |  |
| direct_map_cache_0001 | medium | cid003 | PASS | 0/0 | CLEAN | yes |  |
| direct_map_cache_0003 | medium | cid004 | PASS | 0/0 | CLEAN | yes |  |
| dma_xfer_engine_0001 | medium | cid003 | PASS | 0/0 | CLEAN | yes |  |
| door_lock_0001 | medium | cid003 | FAIL | 0/0 | CLEAN | no |  |
| dual_port_memory_0001 | easy | cid016 | PASS | 0/0 | CLEAN | yes |  |
| dual_port_memory_0004 | medium | cid004 | PASS | 0/0 | CLEAN | yes |  |
| dynamic_equalizer_0001 | hard | cid003 | FAIL | 0/0 | CLEAN | no |  |
| dynamic_equalizer_0004 | hard | cid004 | PASS | 0/0 | CLEAN | yes |  |
| dynamic_equalizer_0008 | hard | cid005 | FAIL | 0/0 | CLEAN | no |  |
| elevator_control_0004 | medium | cid004 | FAIL | 0/0 | CLEAN | no |  |
| ethernet_mii_0004 | medium | cid003 | PASS | 0/0 | CLEAN | yes |  |
| ethernet_mii_0006 | hard | cid003 | FAIL | 0/0 | CLEAN | no |  |
| event_scheduler_0001 | easy | cid003 | PASS | 0/0 | CLEAN | yes |  |
| event_scheduler_0004 | medium | cid004 | PASS | 0/0 | CLEAN | yes |  |
| event_storing_0001 | hard | cid005 | PASS | 0/0 | CLEAN | yes |  |
| fixed_arbiter_0010 | easy | cid004 | PASS | 0/0 | CLEAN | yes |  |
| gcd_0007 | hard | cid005 | PASS | 0/0 | CLEAN | yes |  |
| hdbn_codec_0001 | medium | cid005 | FAIL | 0/0 | CLEAN | no |  |
| jpeg_runlength_enc_0001 | hard | cid005 | FAIL | 0/0 | CLEAN | no |  |
| lfsr_0001 | easy | cid016 | PASS | 0/0 | CLEAN | yes |  |
| lfsr_0005 | easy | cid016 | PASS | 0/0 | CLEAN | yes |  |
| low_power_channel_0001 | medium | cid005 | PASS | 0/0 | CLEAN | yes |  |
| monte_carlo_0006 | hard | cid016 | PASS | 0/0 | CLEAN | yes |  |
| multiplexer_0001 | medium | cid003 | PASS | 0/0 | CLEAN | yes |  |
| nbit_swizzling_0001 | easy | cid003 | PASS | 0/0 | CLEAN | yes |  |
| nmea_gps_0008 | medium | cid004 | FAIL | 0/0 | CLEAN | no |  |
| phase_rotation_0010 | medium | cid005 | FAIL | 0/0 | CLEAN | no |  |
| phase_rotation_0013 | medium | cid004 | FAIL | 0/0 | CLEAN | no |  |
| phase_rotation_0015 | medium | cid004 | PASS | 0/0 | CLEAN | yes |  |
| phase_rotation_0019 | medium | cid004 | PASS | 0/0 | CLEAN | yes |  |
| phase_rotation_0028 | hard | cid005 | FAIL | 0/0 | CLEAN | no |  |
| phase_rotation_0031 | hard | cid004 | FAIL | 0/0 | CLEAN | no |  |
| phase_rotation_0038 | medium | cid003 | FAIL | 0/0 | CLEAN | no |  |
| poly_decimator_0001 | medium | cid005 | FAIL | 0/0 | CLEAN | no |  |
| prbs_0001 | medium | cid005 | FAIL | 0/0 | CLEAN | no |  |
| programmable_fsm_dynamic_state_encoding_0001 | easy | cid004 | PASS | 0/0 | CLEAN | yes |  |
| queue_0001 | medium | cid003 | FAIL | 0/0 | CLEAN | no |  |
| rc5_0001 | hard | cid003 | FAIL | 0/0 | CLEAN | no |  |
| rgb_color_space_conversion_0001 | medium | cid003 | PASS | 0/0 | CLEAN | yes |  |
| rgb_color_space_conversion_0004 | medium | cid004 | PASS | 0/0 | CLEAN | yes |  |
| secure_apb_history_shift_register_0001 | hard | cid004 | FAIL | 0/0 | CLEAN | no |  |
| sigma_delta_audio_0001 | medium | cid003 | PASS | 0/0 | CLEAN | yes |  |
| signed_comparator_0001 | medium | cid003 | PASS | 0/0 | CLEAN | yes |  |
| sorter_0009 | easy | cid004 | PASS | 0/0 | CLEAN | yes |  |
| sorter_0016 | medium | cid005 | PASS | 0/0 | CLEAN | yes |  |
| sorter_0026 | hard | cid005 | PASS | 0/0 | CLEAN | yes |  |
| spi_complex_mult_0002 | medium | cid003 | FAIL | 0/0 | CLEAN | no |  |
| swizzler_0001 | medium | cid003 | PASS | 0/0 | CLEAN | yes |  |
| swizzler_0005 | medium | cid005 | FAIL | 0/0 | CLEAN | no |  |
| sync_serial_communication_0001 | medium | cid003 | PASS | 0/0 | CLEAN | yes |  |
| systolic_array_0001 | medium | cid005 | PASS | 0/0 | CLEAN | yes |  |
| thermostat_secure_0001 | hard | cid004 | FAIL | 0/0 | CLEAN | no |  |
| traffic_light_controller_0001 | hard | cid004 | FAIL | 0/0 | CLEAN | no |  |
| ttc_lite_0001 | medium | cid003 | FAIL | 0/0 | CLEAN | no |  |
| universal_shift_reg_0001 | medium | cid003 | PASS | 0/0 | CLEAN | yes |  |
| universal_shift_reg_0003 | medium | cid004 | PASS | 0/0 | CLEAN | yes |  |
