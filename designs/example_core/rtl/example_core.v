// example_core — a tiny synthesizable block used by the bundled demo design.
// Not a real CPU; just enough RTL to exercise the flow plumbing.
module example_core #(
    parameter WIDTH = 8
) (
    input  wire             clk,
    input  wire             rst_n,
    input  wire             en,
    input  wire [WIDTH-1:0] a,
    input  wire [WIDTH-1:0] b,
    output reg  [WIDTH-1:0] y
);
    always @(posedge clk or negedge rst_n) begin
        if (!rst_n)
            y <= {WIDTH{1'b0}};
        else if (en)
            y <= a + b;
    end
endmodule
