const {binary, humidity, numeric, temperature} = require('zigbee-herdsman-converters/lib/modernExtend');
const e = require('zigbee-herdsman-converters/lib/exposes');
const {determineEndpoint} = require('zigbee-herdsman-converters/lib/utils');

const ea = e.access;

function actionButton({name, label, cluster, attribute, value = 1, description}) {
    let expose = e.enum(name, ea.SET, ['Start'])
        .withDescription(description)
        .withCategory('config');
    if (label !== undefined) expose = expose.withLabel(label);

    return {
        exposes: [expose],
        toZigbee: [{
            key: [name],
            convertSet: async (entity, key, val, meta) => {
                if (val !== 'Start') {
                    throw new Error(`Unexpected value ${JSON.stringify(val)} for ${key}, expected 'Start'`);
                }
                await determineEndpoint(entity, meta, cluster).write(cluster, {
                    [attribute.ID]: {value, type: attribute.type},
                });
            },
        }],
        isModernExtend: true,
    };
}

const definition = {
    zigbeeModel: ['Alab-CO2-1.0', 'Alab-CO2-1.1'],
    model: 'Alab-CO2-1.1',
    vendor: 'Alab',
    description: 'Zigbee CO2 sensor',
    // Non-default version makes Zigbee2MQTT automatically re-run configure on rollout.
    version: '1.0.0',
    extend: [
        temperature({
            reporting: {min: '10_SECONDS', max: 900, change: 10},
        }),
        humidity({
            reporting: {min: '10_SECONDS', max: 900, change: 50},
        }),
        numeric({
            name: 'co2',
            cluster: 'msCO2',
            label: 'CO2',
            // Alab-CO2-1.0/1.1 reports raw uint16 ppm on 0x0000 instead of ZCL singlePrec (0x39);
            // passing 'measuredValue' makes configReport send 0x39 and fail with INVALID_DATA_TYPE.
            attribute: {ID: 0x0000, type: 0x21},
            reporting: {min: '10_SECONDS', max: '5_MINUTES', change: 10},
            description: 'Measured CO2 concentration',
            unit: 'ppm',
            access: 'STATE_GET',
        }),
        actionButton({
            name: 'calibration_nitrogen',
            label: 'Nitrogen calibration',
            cluster: 'msCO2',
            attribute: {ID: 0x1000, type: 0x21},
            description: 'Calibrate zero point in a pure nitrogen atmosphere.',
        }),
        actionButton({
            name: 'calibration_background',
            label: 'Background calibration',
            cluster: 'msCO2',
            attribute: {ID: 0x1001, type: 0x21},
            description: 'Calibrate baseline to 400 ppm after 3–5 minutes in fresh outdoor air.',
        }),
        // 0x1002 can read 0 (Disabled) while automatic baseline correction appears active: some
        // sensors reading 0 still step from below 400 ppm back to ~400 ppm within a minute.
        // 'Disabled' alone does not prove ABC is off; check CO2 history before toggling it.
        binary({
            name: 'abc',
            label: 'ABC',
            valueOn: ['Active', 1],
            valueOff: ['Disabled', 0],
            cluster: 'msCO2',
            attribute: {ID: 0x1002, type: 0x21},
            entityCategory: 'config',
            description: 'Automatic Baseline Correction (ABC). Periodically recalibrates to the lowest observed CO2 level.',
        }),
        numeric({
            name: 'abc_period',
            label: 'ABC period',
            valueMin: 0,
            valueMax: 65535,
            valueStep: 1,
            unit: 'h',
            cluster: 'msCO2',
            attribute: {ID: 0x1003, type: 0x21},
            entityCategory: 'config',
            description: 'Automatic Baseline Correction period in hours (SenseAir S8 default: 180 h).',
        }),
        numeric({
            name: 'altitude',
            label: 'Altitude',
            valueMin: 0,
            valueMax: 3000,
            valueStep: 1,
            unit: 'm',
            cluster: 'msCO2',
            attribute: {ID: 0x1009, type: 0x21},
            entityCategory: 'config',
            description: 'SCD4X height above sea level (0–3000 m).',
        }),
        numeric({
            name: 'ambient_pressure',
            label: 'Ambient pressure',
            valueMin: 70000,
            valueMax: 120000,
            valueStep: 1,
            unit: 'Pa',
            cluster: 'msCO2',
            attribute: {ID: 0x1010, type: 0x23},
            entityCategory: 'config',
            description: 'SCD4X ambient pressure compensation (70000–120000 Pa; default 101300 Pa). Overrides altitude compensation.',
            // Device reports 0 when no ambient pressure override is set (falling back to altitude);
            // map out-of-range values to null so HA MQTT number resets to unknown instead of logging errors.
            fzConvert: (model, msg) => {
                const value = msg.data[0x1010];
                if (typeof value !== 'number') return;
                return {ambient_pressure: value >= 70000 && value <= 120000 ? value : null};
            },
        }),
        actionButton({
            name: 'factory_reset',
            label: 'Factory reset',
            cluster: 'msCO2',
            attribute: {ID: 0x1011, type: 0x10},
            description: 'Factory-reset the SCD4X sensor (clears calibration and compensation settings).',
        }),
    ],
    meta: {},
};

module.exports = definition;
