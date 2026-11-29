package com.vortexapp.dublaj

import android.app.Activity
import android.os.Bundle
import android.view.Gravity
import android.widget.LinearLayout
import android.widget.TextView
import androidx.appcompat.app.AppCompatActivity
import com.android.billingclient.api.BillingClient
import com.android.billingclient.api.BillingClientStateListener
import com.android.billingclient.api.BillingResult
import com.android.billingclient.api.QueryProductDetailsParams
import com.android.billingclient.api.ProductDetails
import com.android.billingclient.api.PendingPurchasesParams

class MainActivity : AppCompatActivity() {
    private lateinit var billingClient: BillingClient
    private lateinit var connectionStatus: TextView
    private lateinit var catalogStatus: TextView
    private lateinit var productList: LinearLayout

    // These IDs must be created with matching product types in Google Play Console.
    private val subscriptionIds = listOf(
        "dub_laj_starter_100_monthly",
        "dub_laj_pro_500_monthly",
        "dub_laj_studio_1000_monthly"
    )
    private val topUpIds = listOf(
        "dub_laj_topup_50",
        "dub_laj_topup_100"
    )

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)
        connectionStatus = findViewById(R.id.connectionStatus)
        catalogStatus = findViewById(R.id.catalogStatus)
        productList = findViewById(R.id.productList)

        billingClient = BillingClient.newBuilder(this)
            .setListener { billingResult, purchases ->
                // Purchase tokens must be sent to the authenticated backend and verified
                // with Google Play Developer API before any minutes are credited.
                runOnUiThread {
                    if (billingResult.responseCode == BillingClient.BillingResponseCode.OK && !purchases.isNullOrEmpty()) {
                        catalogStatus.text = "Satın alma alındı. Dakikalar sunucu doğrulamasından sonra yüklenecek."
                    } else if (billingResult.responseCode != BillingClient.BillingResponseCode.USER_CANCELED) {
                        catalogStatus.text = "Satın alma tamamlanamadı: ${billingResult.debugMessage}"
                    }
                }
            }
            .enablePendingPurchases(PendingPurchasesParams.newBuilder().enableOneTimeProducts().build())
            .enableAutoServiceReconnection()
            .build()

        connectBilling()
    }

    private fun connectBilling() {
        billingClient.startConnection(object : BillingClientStateListener {
            override fun onBillingSetupFinished(result: BillingResult) {
                runOnUiThread {
                    if (result.responseCode == BillingClient.BillingResponseCode.OK) {
                        connectionStatus.text = "Google Play bağlantısı hazır."
                        queryCatalog()
                    } else {
                        connectionStatus.text = "Google Play bağlantısı kurulamadı: ${result.debugMessage}"
                    }
                }
            }

            override fun onBillingServiceDisconnected() {
                runOnUiThread { connectionStatus.text = "Google Play bağlantısı kesildi. Yeniden bağlanılacak." }
            }
        })
    }

    private fun queryCatalog() {
        val products = subscriptionIds.map {
            QueryProductDetailsParams.Product.newBuilder()
                .setProductId(it)
                .setProductType(BillingClient.ProductType.SUBS)
                .build()
        } + topUpIds.map {
            QueryProductDetailsParams.Product.newBuilder()
                .setProductId(it)
                .setProductType(BillingClient.ProductType.INAPP)
                .build()
        }

        val params = QueryProductDetailsParams.newBuilder()
            .setProductList(products)
            .build()

        billingClient.queryProductDetailsAsync(params) { result, response ->
            runOnUiThread {
                productList.removeAllViews()
                if (result.responseCode != BillingClient.BillingResponseCode.OK) {
                    catalogStatus.text = "Paketler alınamadı: ${result.debugMessage}"
                    return@runOnUiThread
                }
                val details = response.productDetailsList
                if (details.isEmpty()) {
                    catalogStatus.text = "Play Console'da paketler henüz oluşturulmamış veya test hesabına açılmamış."
                    return@runOnUiThread
                }
                catalogStatus.text = "Google Play'den bulunan paketler:"
                details.forEach { addProductRow(it) }
            }
        }
    }

    private fun addProductRow(product: ProductDetails) {
        val row = TextView(this).apply {
            val price = product.subscriptionOfferDetails
                ?.firstOrNull()?.pricingPhases?.pricingPhaseList?.lastOrNull()?.formattedPrice
                ?: product.oneTimePurchaseOfferDetails?.formattedPrice
                ?: "Fiyat Play Store'da gösterilecek"
            text = "${product.name}\n$price"
            textSize = 16f
            setTextColor(0xFFFFFFFF.toInt())
            setPadding(18, 18, 18, 18)
            gravity = Gravity.CENTER_VERTICAL
            setBackgroundColor(0xFF182137.toInt())
        }
        val params = LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT,
            LinearLayout.LayoutParams.WRAP_CONTENT
        ).apply { bottomMargin = 12 }
        productList.addView(row, params)
        // Purchase launch is intentionally gated until server-side token verification
        // and authenticated account binding are implemented.
    }

    override fun onDestroy() {
        if (::billingClient.isInitialized) billingClient.endConnection()
        super.onDestroy()
    }
}
