// SPDX-License-Identifier: Apache-2.0
package com.qualcomm.qcrilmsgtunnel;

interface IQcrilMsgTunnel {
    // Transaction 1 in the Qualcomm tunnel shipped with LightOS.
    int sendOemRilRequestRaw(in byte[] request, out byte[] response, int phoneId);
}
