# Firmware (placeholder)

Load-cell (HX711-class ADC) firmware for the kitchen scale goes here. Not written yet.
The backend never depends on it: `app.sensors.base.Scale` is the interface and
`app.sensors.sim_scale.SimulatedScale` is the simulator used by tests and the console.
