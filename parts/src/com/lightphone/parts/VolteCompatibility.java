// SPDX-License-Identifier: Apache-2.0
package com.lightphone.parts;

import android.content.Context;
import android.content.pm.PackageManager;
import android.os.Build;
import android.os.UserHandle;
import android.os.UserManager;
import android.provider.Settings;
import android.telephony.CarrierConfigManager;
import android.telephony.SubscriptionManager;
import android.telephony.TelephonyManager;
import android.util.Log;

/** Store the opt-in carrier policy separately from Android's carrier override bundles. */
final class VolteCompatibility {
    static final String PREFERENCE = "lp3_volte_compatibility";
    private static final String SETTING_PREFIX = "lp3_volte_compat_";

    private VolteCompatibility() {}

    static boolean isSupported(Context context) {
        return "LightPhoneIII".equals(Build.DEVICE)
                && context.getPackageManager().hasSystemFeature(
                        PackageManager.FEATURE_TELEPHONY_SUBSCRIPTION);
    }

    static boolean canConfigure(Context context) {
        UserManager users = context.getSystemService(UserManager.class);
        return UserHandle.myUserId() == UserHandle.USER_SYSTEM
                && users != null
                && !users.hasUserRestriction(UserManager.DISALLOW_CONFIG_MOBILE_NETWORKS);
    }

    static int subscriptionId(Context context) {
        if (!isSupported(context)) return SubscriptionManager.INVALID_SUBSCRIPTION_ID;
        TelephonyManager phones = context.getSystemService(TelephonyManager.class);
        if (phones == null) return SubscriptionManager.INVALID_SUBSCRIPTION_ID;
        int[] candidates = {SubscriptionManager.getDefaultVoiceSubscriptionId(),
                SubscriptionManager.getDefaultDataSubscriptionId(),
                SubscriptionManager.getDefaultSubscriptionId()};
        for (int subId : candidates) {
            if (!SubscriptionManager.isValidSubscriptionId(subId)) continue;
            int slot = SubscriptionManager.getSlotIndex(subId);
            if (slot >= 0 && phones.getSimState(slot) == TelephonyManager.SIM_STATE_READY) {
                return subId;
            }
        }
        return SubscriptionManager.INVALID_SUBSCRIPTION_ID;
    }

    static boolean isEnabled(Context context, int subId) {
        return SubscriptionManager.isValidSubscriptionId(subId)
                && Settings.Global.getInt(context.getContentResolver(),
                        SETTING_PREFIX + subId, 0) == 1;
    }

    static boolean setEnabled(Context context, int subId, boolean enabled) {
        if (!canConfigure(context) || subId != subscriptionId(context)
                || !SubscriptionManager.isValidSubscriptionId(subId)) return false;
        CarrierConfigManager configs = context.getSystemService(CarrierConfigManager.class);
        if (configs == null) return false;
        String setting = SETTING_PREFIX + subId;
        int oldValue = Settings.Global.getInt(context.getContentResolver(), setting, 0);
        if (!Settings.Global.putInt(context.getContentResolver(), setting, enabled ? 1 : 0)) {
            return false;
        }
        try {
            configs.notifyConfigChangedForSubId(subId);
            return true;
        } catch (IllegalArgumentException | SecurityException | UnsupportedOperationException e) {
            Settings.Global.putInt(context.getContentResolver(), setting, oldValue);
            Log.w("LP3VoLTE", "Could not refresh carrier configuration", e);
            return false;
        }
    }
}
