// SPDX-License-Identifier: Apache-2.0
package com.lightphone.radioready;

import android.app.Application;
import android.content.BroadcastReceiver;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.ServiceConnection;
import android.os.Handler;
import android.os.HandlerThread;
import android.os.IBinder;
import android.os.Process;
import android.os.RemoteException;
import android.os.ServiceManager;
import android.os.SystemClock;
import android.telephony.SubscriptionManager;
import android.telephony.TelephonyCallback;
import android.telephony.TelephonyManager;
import android.telephony.ims.ImsException;
import android.telephony.ims.ImsMmTelManager;
import android.telephony.ims.feature.ImsFeature;
import android.util.Log;
import android.util.SparseArray;

import com.android.internal.telephony.ITelephony;
import com.qualcomm.qcrilmsgtunnel.IQcrilMsgTunnel;

import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.nio.charset.StandardCharsets;

public final class RadioReadyApplication extends Application {
    private static final String TAG = "LP3RadioReady";
    private static final ComponentName TUNNEL = new ComponentName(
            "com.qualcomm.qcrilmsgtunnel",
            "com.qualcomm.qcrilmsgtunnel.QcrilMsgTunnelService");
    private static final int SET_ATEL_UI_STATUS = 0x8001a;
    private static final byte[] OEM_HEADER = "QOEMHOOK".getBytes(StandardCharsets.US_ASCII);
    private static final long IMS_WAIT_MS = 30_000;
    private static final long RETRY_MS = 2_000;
    private static final long SLOW_RETRY_MS = 15_000;

    private final SparseArray<Slot> slots = new SparseArray<>();
    private final Runnable check = this::checkSlots;
    private Handler handler;
    private TelephonyManager telephony;
    private IQcrilMsgTunnel tunnel;
    private boolean bound;
    private long startedAt;

    private final ServiceConnection connection = new ServiceConnection() {
        @Override
        public void onServiceConnected(ComponentName name, IBinder service) {
            tunnel = IQcrilMsgTunnel.Stub.asInterface(service);
            scheduleCheck(0);
        }

        @Override
        public void onServiceDisconnected(ComponentName name) {
            tunnel = null;
            for (int i = 0; i < slots.size(); i++) {
                slots.valueAt(i).sent = false;
            }
        }

        @Override
        public void onBindingDied(ComponentName name) {
            onServiceDisconnected(name);
            unbindService(this);
            bound = false;
            scheduleCheck(RETRY_MS);
        }

        @Override
        public void onNullBinding(ComponentName name) {
            onBindingDied(name);
        }
    };

    @Override
    public void onCreate() {
        super.onCreate();
        if (!Process.myUserHandle().isSystem()) {
            return;
        }
        telephony = getSystemService(TelephonyManager.class);
        HandlerThread thread = new HandlerThread(TAG);
        thread.start();
        handler = new Handler(thread.getLooper());
        startedAt = SystemClock.elapsedRealtime();

        IntentFilter filter = new IntentFilter(TelephonyManager.ACTION_SIM_CARD_STATE_CHANGED);
        filter.addAction(TelephonyManager.ACTION_SIM_APPLICATION_STATE_CHANGED);
        filter.addAction(TelephonyManager.ACTION_MULTI_SIM_CONFIG_CHANGED);
        registerReceiver(new BroadcastReceiver() {
            @Override
            public void onReceive(Context context, Intent intent) {
                scheduleCheck(0);
            }
        }, filter, null, handler, Context.RECEIVER_EXPORTED);
        scheduleCheck(0);
    }

    private void scheduleCheck(long delay) {
        handler.removeCallbacks(check);
        handler.postDelayed(check, delay);
    }

    private void checkSlots() {
        long retry = SystemClock.elapsedRealtime() - startedAt < IMS_WAIT_MS
                ? RETRY_MS : SLOW_RETRY_MS;
        if (!bound) {
            bound = bindService(new Intent().setComponent(TUNNEL), Context.BIND_AUTO_CREATE,
                    handler::post, connection);
            if (!bound) {
                unbindService(connection);
                scheduleCheck(retry);
                return;
            }
        }
        if (tunnel == null) {
            return;
        }
        ITelephony phone = ITelephony.Stub.asInterface(
                ServiceManager.checkService(Context.TELEPHONY_SERVICE));
        if (phone == null) {
            scheduleCheck(retry);
            return;
        }
        int count = telephony.getActiveModemCount();
        for (int i = slots.size() - 1; i >= 0; i--) {
            if (slots.keyAt(i) >= count) {
                slots.valueAt(i).unregister();
                slots.removeAt(i);
            }
        }
        boolean pending = count == 0;
        for (int phoneId = 0; phoneId < count; phoneId++) {
            int subId = SubscriptionManager.getSubscriptionId(phoneId);
            Slot slot = slots.get(phoneId);
            if (slot == null || slot.subId != subId) {
                if (slot != null) {
                    slot.unregister();
                }
                slot = new Slot(phoneId, subId);
                slots.put(phoneId, slot);
            }
            pending |= !slot.update(phone);
        }
        if (pending) {
            scheduleCheck(retry);
        }
    }

    private final class Slot extends TelephonyCallback
            implements TelephonyCallback.RadioPowerStateListener {
        private final int phoneId;
        private final int subId;
        private final TelephonyManager subscription;
        private boolean sent;
        private boolean imsReady;
        private boolean checkingIms;
        private long imsDeadline;

        Slot(int phoneId, int subId) {
            this.phoneId = phoneId;
            this.subId = subId;
            subscription = SubscriptionManager.isValidSubscriptionId(subId)
                    ? telephony.createForSubscriptionId(subId) : null;
            if (subscription != null) {
                subscription.registerTelephonyCallback(handler::post, this);
            }
        }

        void unregister() {
            if (subscription != null) {
                subscription.unregisterTelephonyCallback(this);
            }
        }

        @Override
        public void onRadioPowerStateChanged(int state) {
            if (state == TelephonyManager.RADIO_POWER_UNAVAILABLE) {
                sent = false;
                imsReady = false;
                checkingIms = false;
                imsDeadline = 0;
            }
            scheduleCheck(0);
        }

        boolean update(ITelephony phone) {
            if (sent) {
                return true;
            }
            try {
                int state = phone.getRadioPowerState(phoneId, getOpPackageName(), null);
                if (state == TelephonyManager.RADIO_POWER_UNAVAILABLE) {
                    return false;
                }
                int simState = telephony.getSimState(phoneId);
                if (simState == TelephonyManager.SIM_STATE_UNKNOWN
                        || simState == TelephonyManager.SIM_STATE_NOT_READY) {
                    // Allow the SIM and eSIM profiles to settle at boot.
                    if (SystemClock.elapsedRealtime() - startedAt < IMS_WAIT_MS) {
                        return false;
                    }
                } else if (simState == TelephonyManager.SIM_STATE_READY && !isImsReady()) {
                    return false;
                }
                int result = tunnel.sendOemRilRequestRaw(readyRequest(), new byte[2048], phoneId);
                if (result < 0) {
                    Log.w(TAG, "ATEL ready rejected for slot " + phoneId + ": " + result);
                    return false;
                }
                sent = true;
                Log.i(TAG, "ATEL ready acknowledged for slot " + phoneId);
                return true;
            } catch (RemoteException e) {
                return false;
            }
        }

        private boolean isImsReady() {
            if (subscription == null || imsReady) {
                return true;
            }
            long now = SystemClock.elapsedRealtime();
            if (imsDeadline == 0) {
                imsDeadline = now + IMS_WAIT_MS;
            }
            // Like LightOS, release the radio even if IMS never becomes available.
            if (now >= imsDeadline) {
                return true;
            }
            if (!checkingIms) {
                checkingIms = true;
                long requestedDeadline = imsDeadline;
                try {
                    ImsMmTelManager.createForSubscriptionId(subId).getFeatureState(
                            handler::post, state -> {
                                if (requestedDeadline != imsDeadline) {
                                    return;
                                }
                                checkingIms = false;
                                if (state == ImsFeature.STATE_READY) {
                                    imsReady = true;
                                    scheduleCheck(0);
                                }
                            });
                } catch (ImsException | IllegalArgumentException e) {
                    checkingIms = false;
                }
            }
            return false;
        }
    }

    private static byte[] readyRequest() {
        return ByteBuffer.allocate(OEM_HEADER.length + 2 * Integer.BYTES + 1)
                .order(ByteOrder.nativeOrder())
                .put(OEM_HEADER)
                .putInt(SET_ATEL_UI_STATUS)
                .putInt(1)
                .put((byte) 1)
                .array();
    }
}
