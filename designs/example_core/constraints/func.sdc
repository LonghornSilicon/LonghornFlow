# Functional-mode timing constraints for example_core (10 ns / 100 MHz).
create_clock -name clk -period 10.0 [get_ports clk]
set_clock_uncertainty 0.10 [get_clocks clk]
set_input_delay  2.0 -clock clk [remove_from_collection [all_inputs] [get_ports clk]]
set_output_delay 2.0 -clock clk [all_outputs]
set_driving_cell -lib_cell sky130_fd_sc_hd__inv_2 [all_inputs]
set_load 0.05 [all_outputs]
