package com.vortexapp.dublaj

import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.view.View
import android.widget.Button
import android.widget.CheckBox
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.TextView
import androidx.activity.result.PickVisualMediaRequest
import androidx.activity.result.contract.ActivityResultContracts
import androidx.appcompat.app.AppCompatActivity
import com.android.billingclient.api.BillingClient
import com.android.billingclient.api.BillingClientStateListener
import com.android.billingclient.api.BillingFlowParams
import com.android.billingclient.api.BillingResult
import com.android.billingclient.api.PendingPurchasesParams
import com.android.billingclient.api.ProductDetails
import com.android.billingclient.api.Purchase
import com.android.billingclient.api.QueryProductDetailsParams
import com.android.billingclient.api.QueryPurchasesParams
import org.json.JSONObject
import java.util.concurrent.Executors

class MainActivity : AppCompatActivity() {
    private lateinit var api: Api
    private lateinit var billingClient: BillingClient
    private val io = Executors.newSingleThreadExecutor()
    private val main = Handler(Looper.getMainLooper())

    private lateinit var statusText: TextView
    private lateinit var authSection: View
    private lateinit var accountSection: View
    private lateinit var accountText: TextView
    private lateinit var walletText: TextView
    private lateinit var consentCheck: CheckBox
    private lateinit var pickVideoButton: Button
    private lateinit var jobProgress: ProgressBar
    private lateinit var jobText: TextView
    private lateinit var openResultButton: Button
    private lateinit var catalogStatus: TextView
    private lateinit var productList: LinearLayout

    private var resultUrl: String? = null

    // These IDs must exist in Play Console with matching product types.
    // Minutes per product are decided by the server (backend/app/billing.py).
    private val subscriptionIds = listOf(
        "dub_laj_starter_100_monthly",
        "dub_laj_pro_500_monthly",
        "dub_laj_studio_1000_monthly"
    )
    private val topUpIds = listOf("dub_laj_topup_50", "dub_laj_topup_100")

    private val pickVideo = registerForActivityResult(ActivityResultContracts.PickVisualMedia()) { uri ->
        if (uri != null) startDub(uri)
    }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)
        api = Api(this)

        statusText = findViewById(R.id.statusText)
        authSection = findViewById(R.id.authSection)
        accountSection = findViewById(R.id.accountSection)
        accountText = findViewById(R.id.accountText)
        walletText = findViewById(R.id.walletText)
        consentCheck = findViewById(R.id.consentCheck)
        pickVideoButton = findViewById(R.id.pickVideoButton)
        jobProgress = findViewById(R.id.jobProgress)
        jobText = findViewById(R.id.jobText)
        openResultButton = findViewById(R.id.openResultButton)
        catalogStatus = findViewById(R.id.catalogStatus)
        productList = findViewById(R.id.productList)

        val email = findViewById<EditText>(R.id.emailInput)
        val password = findViewById<EditText>(R.id.passwordInput)
        findViewById<Button>(R.id.loginButton).setOnClickListener {
            background({ api.login(email.text.toString().trim(), password.text.toString()) }) { showAccount() }
        }
        findViewById<Button>(R.id.signupButton).setOnClickListener {
            background({ api.signUp(email.text.toString().trim(), password.text.toString()) }) { ready ->
                if (ready) showAccount()
                else showStatus("Kayıt oluşturuldu. E-postana gelen doğrulama bağlantısını aç, sonra giriş yap.")
            }
        }
        findViewById<Button>(R.id.logoutButton).setOnClickListener {
            api.logout()
            showAuth()
        }
        pickVideoButton.setOnClickListener {
            if (!consentCheck.isChecked) {
                showStatus("Devam etmek için video ve ses izni kutusunu işaretle.")
            } else {
                pickVideo.launch(PickVisualMediaRequest(ActivityResultContracts.PickVisualMedia.VideoOnly))
            }
        }
        openResultButton.setOnClickListener {
            resultUrl?.let { startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(it))) }
        }

        billingClient = BillingClient.newBuilder(this)
            .setListener { result, purchases ->
                if (result.responseCode == BillingClient.BillingResponseCode.OK && purchases != null) {
                    purchases.forEach { verify(it) }
                } else if (result.responseCode != BillingClient.BillingResponseCode.USER_CANCELED) {
                    main.post { showStatus("Satın alma tamamlanamadı: ${result.debugMessage}") }
                }
            }
            .enablePendingPurchases(PendingPurchasesParams.newBuilder().enableOneTimeProducts().build())
            .enableAutoServiceReconnection()
            .build()
        connectBilling()

        if (!api.isConfigured) showStatus("Uygulama ayarları eksik: SUPABASE_URL ve SUPABASE_ANON_KEY ile derlenmeli.")
        if (api.isLoggedIn) showAccount() else showAuth()
    }

    override fun onResume() {
        super.onResume()
        if (api.isLoggedIn) {
            refreshWallet()
            syncPurchases()
        }
    }

    private fun showAuth() {
        authSection.visibility = View.VISIBLE
        accountSection.visibility = View.GONE
    }

    private fun showAccount() {
        statusText.visibility = View.GONE
        authSection.visibility = View.GONE
        accountSection.visibility = View.VISIBLE
        accountText.text = api.email
        refreshWallet()
        syncPurchases()
    }

    private fun showStatus(message: String) {
        statusText.text = message
        statusText.visibility = View.VISIBLE
    }

    private fun showWallet(wallet: JSONObject) {
        if (!wallet.has("free_minutes")) return
        walletText.text = "${wallet.optInt("free_minutes") + wallet.optInt("paid_minutes")} dakika " +
            "(${wallet.optInt("free_minutes")} ücretsiz + ${wallet.optInt("paid_minutes")} paket)"
    }

    private fun refreshWallet() = background({ api.wallet() }) { showWallet(it) }

    /** Runs [work] off the main thread and shows errors; [done] runs on the main thread. */
    private fun <T> background(work: () -> T, done: (T) -> Unit) {
        io.execute {
            try {
                val value = work()
                main.post { done(value) }
            } catch (e: Exception) {
                main.post {
                    if (e is ApiException && e.code == 401 && !api.isLoggedIn) showAuth()
                    showStatus(e.message ?: "Bir hata oluştu.")
                }
            }
        }
    }

    // ---- Dubbing ----

    private fun startDub(uri: Uri) {
        pickVideoButton.isEnabled = false
        openResultButton.visibility = View.GONE
        jobProgress.visibility = View.VISIBLE
        jobProgress.progress = 1
        jobText.text = "Video yükleniyor…"
        // Own thread: upload and polling can take minutes and must not block wallet/purchase calls.
        Thread {
            try {
                val job = api.uploadVideo(uri)
                main.post {
                    showWallet(job)
                    jobText.text = "${job.optInt("charged_minutes")} dakika düşüldü. " + job.optString("message")
                }
                pollJob(job.getString("id"))
            } catch (e: Exception) {
                main.post {
                    pickVideoButton.isEnabled = true
                    jobProgress.visibility = View.GONE
                    jobText.text = e.message ?: "Video yüklenemedi."
                }
            }
        }.start()
    }

    private fun pollJob(jobId: String) {
        while (true) {
            Thread.sleep(5_000)
            val job = try { api.job(jobId) } catch (e: Exception) { continue }
            val status = job.optString("status")
            main.post {
                jobProgress.progress = job.optInt("progress")
                jobText.text = job.optString("message")
            }
            if (status == "completed" || status == "failed") {
                main.post {
                    pickVideoButton.isEnabled = true
                    jobProgress.visibility = View.GONE
                    if (status == "completed") {
                        resultUrl = api.downloadUrl(job.optString("download_url"))
                        openResultButton.visibility = View.VISIBLE
                    } else if (job.optBoolean("refunded")) {
                        jobText.text = job.optString("message") + "\nDakikan iade edildi."
                    }
                }
                refreshWallet()
                return
            }
        }
    }

    // ---- Google Play Billing ----

    private fun connectBilling() {
        billingClient.startConnection(object : BillingClientStateListener {
            override fun onBillingSetupFinished(result: BillingResult) {
                main.post {
                    if (result.responseCode == BillingClient.BillingResponseCode.OK) {
                        queryCatalog()
                        if (api.isLoggedIn) syncPurchases()
                    } else {
                        catalogStatus.text = "Google Play bağlantısı kurulamadı: ${result.debugMessage}"
                    }
                }
            }

            override fun onBillingServiceDisconnected() {
                main.post { catalogStatus.text = "Google Play bağlantısı kesildi. Yeniden bağlanılacak." }
            }
        })
    }

    private fun queryCatalog() {
        val products = subscriptionIds.map {
            QueryProductDetailsParams.Product.newBuilder().setProductId(it)
                .setProductType(BillingClient.ProductType.SUBS).build()
        } + topUpIds.map {
            QueryProductDetailsParams.Product.newBuilder().setProductId(it)
                .setProductType(BillingClient.ProductType.INAPP).build()
        }
        val params = QueryProductDetailsParams.newBuilder().setProductList(products).build()
        billingClient.queryProductDetailsAsync(params) { result, response ->
            main.post {
                productList.removeAllViews()
                if (result.responseCode != BillingClient.BillingResponseCode.OK) {
                    catalogStatus.text = "Paketler alınamadı: ${result.debugMessage}"
                    return@post
                }
                val order = subscriptionIds + topUpIds
                val details = response.productDetailsList.sortedBy { order.indexOf(it.productId) }
                if (details.isEmpty()) {
                    catalogStatus.text = "Play Console'da paketler henüz oluşturulmamış veya test hesabına açılmamış."
                    return@post
                }
                catalogStatus.text = "Dakikalar satın alındıktan sonra hesabına yüklenir."
                details.forEach { addProductButton(it) }
            }
        }
    }

    private fun addProductButton(product: ProductDetails) {
        val subscriptionOffer = product.subscriptionOfferDetails?.firstOrNull()
        val oneTimeOffer = product.oneTimePurchaseOfferDetailsList?.firstOrNull()
        val price = subscriptionOffer?.pricingPhases?.pricingPhaseList?.lastOrNull()?.formattedPrice?.let { "$it / ay" }
            ?: oneTimeOffer?.formattedPrice
            ?: ""
        val button = Button(this).apply {
            text = "${product.name}  ·  $price"
            isAllCaps = false
            setOnClickListener { buy(product, subscriptionOffer?.offerToken ?: oneTimeOffer?.offerToken) }
        }
        productList.addView(button, LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT
        ).apply { bottomMargin = 8 })
    }

    private fun buy(product: ProductDetails, offerToken: String?) {
        if (!api.isLoggedIn) {
            showStatus("Satın almak için önce giriş yap.")
            return
        }
        val productParams = BillingFlowParams.ProductDetailsParams.newBuilder().setProductDetails(product)
        if (offerToken != null) productParams.setOfferToken(offerToken)
        val flow = BillingFlowParams.newBuilder()
            .setProductDetailsParamsList(listOf(productParams.build()))
            // The server only credits purchases whose account id matches the signed-in user.
            .setObfuscatedAccountId(api.accountHash)
            .build()
        billingClient.launchBillingFlow(this, flow)
    }

    /** Re-sends owned purchases so the server credits anything missed (renewals, app closed mid-purchase). */
    private fun syncPurchases() {
        if (!billingClient.isReady) return
        listOf(BillingClient.ProductType.SUBS, BillingClient.ProductType.INAPP).forEach { type ->
            billingClient.queryPurchasesAsync(QueryPurchasesParams.newBuilder().setProductType(type).build()) { result, purchases ->
                if (result.responseCode == BillingClient.BillingResponseCode.OK) purchases.forEach { verify(it, quiet = true) }
            }
        }
    }

    private fun verify(purchase: Purchase, quiet: Boolean = false) {
        if (purchase.purchaseState == Purchase.PurchaseState.PENDING) {
            if (!quiet) main.post { showStatus("Ödeme bekleniyor. Onaylanınca dakikalar yüklenecek.") }
            return
        }
        if (purchase.purchaseState != Purchase.PurchaseState.PURCHASED) return
        purchase.products.forEach { productId ->
            io.execute {
                try {
                    val result = api.verifyPurchase(productId, purchase.purchaseToken)
                    main.post {
                        showWallet(result)
                        if (result.optString("status") == "credited") {
                            showStatus("${result.optInt("credited_minutes")} dakika hesabına yüklendi.")
                        }
                    }
                } catch (e: Exception) {
                    if (!quiet) main.post { showStatus(e.message ?: "Satın alma doğrulanamadı.") }
                }
            }
        }
    }

    override fun onDestroy() {
        if (::billingClient.isInitialized) billingClient.endConnection()
        io.shutdownNow()
        super.onDestroy()
    }
}
